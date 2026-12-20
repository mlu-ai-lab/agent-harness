"""Lifecycle commands for the private Mac mini deployment (ADR 0232)."""

import argparse
import json
import os
import plistlib
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from deployments.mac_mini.settings import (
    HTTPS_PORT,
    LOOPBACK,
    MARKER,
    SERVER_PORT,
    WEB_PORT,
)

REPO = Path(__file__).resolve().parents[2]
WEB = REPO / "clients/web"
MODULE = "deployments.mac_mini"
ROLES = ("server", "web")
LAUNCHCTL = "/bin/launchctl"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


FETCH = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


class DeploymentError(RuntimeError):
    pass


def executable(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise DeploymentError(f"Install {name} and put it on PATH.")
    return str(Path(path).absolute())


def run(*args: str, cwd: Path = REPO, capture: bool = False) -> str:
    result = subprocess.run(
        args, cwd=cwd, text=True, capture_output=capture, check=False
    )
    if result.returncode:
        # The Serve target contains the marker. Keep its arguments and output private.
        tool = Path(args[0]).name
        raise DeploymentError(f"{tool} exited with status {result.returncode}.")
    return result.stdout or ""


def doppler(*args: str, only: str = "") -> tuple[str, ...]:
    flags = (f"--only-secrets={only}",) if only else ()
    return (
        executable("doppler"),
        "run",
        "--no-fallback",
        "--forward-signals=true",
        *flags,
        "--",
        *args,
    )


def launchctl_state(target: str) -> str:
    return subprocess.run(
        (LAUNCHCTL, "print", target), capture_output=True, text=True, check=False
    ).stdout


def reachable(url: str) -> bool:
    try:
        with FETCH.open(url, timeout=3) as result:
            return result.status == 200
    except OSError, urllib.error.URLError:
        return False


def backend_target() -> str:
    marker = os.environ.get(MARKER, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,}", marker):
        raise DeploymentError(f"Set {MARKER} to a private random URL-safe token.")
    return f"http://{LOOPBACK}:{WEB_PORT}/__serve/{marker}"


def serve_config() -> dict:
    return (
        json.loads(
            run(executable("tailscale"), "serve", "status", "--json", capture=True)
        )
        or {}
    )


def require_free_ingress(config: dict) -> None:
    if (
        str(HTTPS_PORT) in config.get("TCP", {})
        or any(host.endswith(f":{HTTPS_PORT}") for host in config.get("Web", {}))
        or any(
            host.endswith(f":{HTTPS_PORT}") and allowed
            for host, allowed in config.get("AllowFunnel", {}).items()
        )
    ):
        raise DeploymentError(f"Tailscale port {HTTPS_PORT} is already in use.")
    for foreground in config.get("Foreground", {}).values():
        require_free_ingress(foreground)


class Profile:
    def __init__(self, root: Path, label_prefix: str):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]+", label_prefix):
            raise DeploymentError("Use a reverse-DNS launchd label prefix.")
        self.root = root.resolve()
        self.prefix = label_prefix
        self.domain = f"gui/{os.getuid()}"
        self.agents = Path.home() / "Library/LaunchAgents"
        self.state = self.root / "deployment.json"

    def label(self, role: str) -> str:
        return f"{self.prefix}.{role}"

    def service(self, role: str) -> str:
        return f"{self.domain}/{self.label(role)}"

    def plist(self, role: str) -> Path:
        return self.agents / f"{self.label(role)}.plist"

    def compose(self) -> tuple[str, ...]:
        return (
            executable("docker"),
            "compose",
            "--project-name",
            self.prefix.lower().replace(".", "-"),
            "--file",
            str(Path(__file__).with_name("compose.yaml")),
        )

    def start_job(self, role: str) -> None:
        args = (sys.executable, "-m", MODULE, role, str(self.root))
        only = (
            "WEB_ORIGIN,WEB_TAILSCALE_SERVE_MARKER,HARNESS_AGENT"
            if role == "web"
            else ""
        )
        job = {
            "Label": self.label(role),
            "ProgramArguments": list(doppler(*args, only=only)),
            "WorkingDirectory": str(REPO),
            "EnvironmentVariables": {
                "PATH": os.environ["PATH"],
                "HOME": str(Path.home()),
            },
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 5,
            "StandardOutPath": str(self.root / f"{role}.log"),
            "StandardErrorPath": str(self.root / f"{role}.log"),
            "Umask": 0o077,
        }
        with self.plist(role).open("xb") as stream:
            plistlib.dump(job, stream)
        run(LAUNCHCTL, "bootstrap", self.domain, str(self.plist(role)))

    def wait(self) -> None:
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            if self.ready():
                return
            time.sleep(0.5)
        raise DeploymentError(
            f"Services did not become ready. See logs in {self.root}."
        )

    def ready(self) -> bool:
        return (
            all(
                "state = running" in launchctl_state(self.service(role))
                for role in ROLES
            )
            and reachable(f"http://{LOOPBACK}:{SERVER_PORT}/openapi.json")
            and reachable(f"http://{LOOPBACK}:{WEB_PORT}/healthz")
        )

    def install(self) -> None:
        if not launchctl_state(self.domain):
            raise DeploymentError("Run install from the Mac's signed-in user session.")
        if self.state.exists() or any(
            self.plist(role).exists() or launchctl_state(self.service(role))
            for role in ROLES
        ):
            raise DeploymentError("Uninstall this profile before installing again.")
        for port in (SERVER_PORT, WEB_PORT):
            # Detect occupied listener ports before launchd starts either job.
            with socket.socket() as listener:
                # A recently stopped job can still have connections in TIME_WAIT.
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind((LOOPBACK, port))
        require_free_ingress(serve_config())
        if not (WEB / ".next/BUILD_ID").is_file():
            raise DeploymentError(
                "Build the web app before installing (see the setup guide)."
            )
        executable("node")
        compose = self.compose()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.stat().st_mode & 0o077:
            raise DeploymentError("The profile directory must be private (chmod 700).")
        self.agents.mkdir(parents=True, exist_ok=True)
        with self.state.open("x") as stream:
            json.dump({"label": self.prefix, "published": False}, stream)
        try:
            run(
                *doppler(
                    *compose,
                    "up",
                    "--wait",
                    "--wait-timeout",
                    "60",
                    only="POSTGRES_PASSWORD",
                )
            )
            for role in ROLES:
                self.start_job(role)
            self.wait()
            require_free_ingress(serve_config())
            self.state.write_text(json.dumps({"label": self.prefix, "published": True}))
            run(
                *doppler(
                    sys.executable, "-m", MODULE, "publish", str(self.root), only=MARKER
                )
            )
        except Exception, KeyboardInterrupt:
            self.uninstall()
            raise
        print(f"Installed {self.prefix}. Logs are in {self.root}.")

    def uninstall(self) -> None:
        if not self.state.exists():
            return
        state = json.loads(self.state.read_text())
        if state["label"] != self.prefix:
            raise DeploymentError(
                "The launchd label prefix does not match this profile."
            )
        if state["published"]:
            config = serve_config()
            for host, web in config.get("Web", {}).items():
                if not host.endswith(f":{HTTPS_PORT}"):
                    continue
                proxy = web.get("Handlers", {}).get("/", {}).get("Proxy", "")
                if proxy.startswith(f"http://{LOOPBACK}:{WEB_PORT}/__serve/"):
                    run(
                        executable("tailscale"),
                        "serve",
                        "--bg",
                        f"--https={HTTPS_PORT}",
                        "off",
                        capture=True,
                    )
                    break
        for role in reversed(ROLES):
            service = self.service(role)
            if launchctl_state(service):
                run(LAUNCHCTL, "bootout", service)
                # bootout hands shutdown to launchd. Wait until the job is absent
                # before removing its plist or taking down the database.
                deadline = time.monotonic() + 15
                while launchctl_state(service):
                    if time.monotonic() >= deadline:
                        raise DeploymentError(f"launchd has not removed {service}.")
                    time.sleep(0.2)
            self.plist(role).unlink(missing_ok=True)
        run(*self.compose(), "down")
        self.state.unlink()


def serve_web() -> None:
    backend_target()
    origin = os.environ["WEB_ORIGIN"]
    validate_origin(origin)
    os.environ.update(
        NODE_ENV="production",
        WEB_SIGN_IN="tailscale",
        PORT=str(WEB_PORT),
        HARNESS_URL=f"http://{LOOPBACK}:{SERVER_PORT}",
    )
    os.chdir(WEB)
    node = executable("node")
    os.execv(node, (node, "server.mjs"))


def validate_origin(url: str) -> str:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.port != HTTPS_PORT
        or not parsed.hostname
        or not parsed.hostname.endswith(".ts.net")
        or parsed.netloc != f"{parsed.hostname}:{HTTPS_PORT}"
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        raise DeploymentError(
            f"Use https://<Mac-name>.<tailnet>.ts.net:{HTTPS_PORT} as WEB_ORIGIN."
        )
    return url


def probe(url: str, *, off_tailnet: bool) -> None:
    origin = validate_origin(url)
    try:
        with FETCH.open(origin + "/", timeout=8) as response:
            if (
                not off_tailnet
                and response.status == 200
                and response.url.rstrip("/") == origin
            ):
                print("The web app is reachable over the tailnet.")
                return
    except urllib.error.HTTPError as error:
        raise DeploymentError(
            f"The endpoint responded with HTTP {error.code}."
        ) from None
    except urllib.error.URLError as error:
        if (
            off_tailnet
            and isinstance(error.reason, OSError)
            and not isinstance(error.reason, ssl.SSLError)
        ):
            print("The web app is unreachable from this network.")
            return
        raise DeploymentError(
            "HTTPS could not be verified from this network."
        ) from None
    raise DeploymentError("The endpoint was reachable or redirected unexpectedly.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=(
            "install",
            "uninstall",
            "check",
            "tailnet",
            "off-tailnet",
            "server",
            "web",
            "publish",
        ),
    )
    parser.add_argument("target")
    parser.add_argument("label_prefix", nargs="?")
    args = parser.parse_args()
    try:
        if args.action in ("tailnet", "off-tailnet"):
            probe(args.target, off_tailnet=args.action == "off-tailnet")
        elif args.action == "server":
            from deployments.mac_mini.server import serve

            serve(Path(args.target))
        elif args.action == "web":
            serve_web()
        elif args.action == "publish":
            run(
                executable("tailscale"),
                "serve",
                "--bg",
                "--yes",
                f"--https={HTTPS_PORT}",
                backend_target(),
                capture=True,
            )
        else:
            if args.label_prefix is None:
                parser.error("Provide the profile directory and label prefix.")
            if sys.platform != "darwin":
                raise DeploymentError("The Mac mini profile requires macOS.")
            profile = Profile(Path(args.target), args.label_prefix)
            if args.action == "install":
                profile.install()
            elif args.action == "uninstall":
                profile.uninstall()
            elif profile.ready():
                config = serve_config()
                target = any(
                    host.endswith(f":{HTTPS_PORT}")
                    and web.get("Handlers", {})
                    .get("/", {})
                    .get("Proxy", "")
                    .startswith(f"http://{LOOPBACK}:{WEB_PORT}/__serve/")
                    and not config.get("AllowFunnel", {}).get(host, False)
                    for host, web in config.get("Web", {}).items()
                )
                if not target:
                    raise DeploymentError(
                        "The private Serve route is missing or public."
                    )
                print("Both services are ready and the Serve route is private.")
            else:
                raise DeploymentError(
                    f"Services are unavailable. See logs in {profile.root}."
                )
    except (DeploymentError, OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()

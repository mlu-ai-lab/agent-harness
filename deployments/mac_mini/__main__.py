"""Lifecycle commands for the private Mac mini deployment (ADR 0232)."""

import argparse
import json
import os
import plistlib
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from deployments.mac_mini.settings import (
    LOOPBACK,
    MARKER,
    SERVER_HEALTH,
    WEB_HEALTH,
    DeploymentError,
    Ports,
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


def executable(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise DeploymentError(f"Install {name} and put it on PATH.")
    return str(Path(path).absolute())


def run(
    *args: str,
    capture: bool = False,
    input_text: str | None = None,
    env: dict[str, str] | None = None,
) -> str:
    result = subprocess.run(
        args,
        cwd=REPO,
        text=True,
        capture_output=capture,
        input=input_text,
        env=env,
        check=False,
    )
    if result.returncode:
        # External command output can include credentials or the Serve target.
        raise DeploymentError(
            f"{Path(args[0]).name} exited with status {result.returncode}."
        )
    return result.stdout or ""


class Doppler:
    config = "prd_mac_mini"

    def __init__(self) -> None:
        self.path = executable("doppler")
        self.project = os.environ.get("MAC_MINI_DOPPLER_PROJECT", "agent-harness")
        self.scope = (f"--project={self.project}", f"--config={self.config}")

    def ensure_config(self) -> None:
        try:
            run(self.path, "configs", "get", *self.scope, capture=True)
        except DeploymentError:
            try:
                run(
                    self.path,
                    "configs",
                    "create",
                    self.config,
                    f"--project={self.project}",
                    "--environment=prd",
                    capture=True,
                )
                run(self.path, "configs", "get", *self.scope, capture=True)
            except DeploymentError:
                raise DeploymentError(
                    "Cannot access or create Doppler config prd_mac_mini. "
                    "Run doppler login and check project and production environment access."
                ) from None

    def command(
        self, *args: str, only: str = "", allow_missing: bool = False
    ) -> tuple[str, ...]:
        flags = (f"--only-secrets={only}",) if only else ()
        if allow_missing:
            flags += ("--no-exit-on-missing-only-secrets",)
        return (
            self.path,
            "run",
            *self.scope,
            "--no-fallback",
            "--forward-signals=true",
            *flags,
            "--",
            *args,
        )

    def settings(self, names: tuple[str, ...]) -> dict[str, str]:
        # The install shell must not supply values that are absent from Doppler.
        env = {key: value for key, value in os.environ.items() if key not in names}
        script = "import json, os, sys; print(json.dumps({k: os.getenv(k, '') for k in sys.argv[1:]}))"
        return json.loads(
            run(
                *self.command(
                    sys.executable,
                    "-c",
                    script,
                    *names,
                    only=",".join(names),
                    allow_missing=True,
                ),
                capture=True,
                env=env,
            )
        )

    def set(self, key: str, value: str) -> None:
        run(
            self.path,
            "secrets",
            "set",
            key,
            *self.scope,
            "--no-interactive",
            capture=True,
            input_text=value + "\n",
        )


def node22() -> str:
    override = os.environ.get("MAC_MINI_NODE")
    candidates = (
        [override]
        if override
        else [
            *(shutil.which("node", path=part) for part in os.get_exec_path() if part),
            "/opt/homebrew/opt/node@22/bin/node",
            "/usr/local/opt/node@22/bin/node",
        ]
    )
    for path in candidates:
        if path and Path(path).is_absolute():
            try:
                version, binary = json.loads(
                    run(
                        path,
                        "--print",
                        "JSON.stringify([process.versions.node, process.execPath])",
                        capture=True,
                    )
                )
            except DeploymentError, OSError, ValueError:
                continue
            if re.fullmatch(r"22\.\d+\.\d+", version) and Path(binary).is_absolute():
                return binary
    raise DeploymentError(
        "Install Node.js 22 or set MAC_MINI_NODE to its absolute path."
    )


def launchctl_state(target: str) -> str:
    return subprocess.run(
        (LAUNCHCTL, "print", target), capture_output=True, text=True, check=False
    ).stdout


def has_health(response, expected: bytes) -> bool:
    return response.status == 200 and response.read(len(expected) + 1) == expected


def reachable(url: str, expected: bytes) -> bool:
    try:
        with FETCH.open(url, timeout=3) as result:
            return has_health(result, expected)
    except OSError:
        return False


def backend_target(port: int, marker: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,}", marker):
        raise DeploymentError(f"Set {MARKER} to a private random URL-safe token.")
    return f"http://{LOOPBACK}:{port}/__serve/{marker}"


def validate_origin(url: str) -> str:
    try:
        parsed = urlsplit(url)
        port = parsed.port
        host = parsed.hostname
        if (
            parsed.scheme == "https"
            and host
            and re.fullmatch(r"[a-z0-9.-]+\.ts\.net", host)
            and parsed.netloc == host + (f":{port}" if port else "")
            and not (parsed.path or parsed.query or parsed.fragment)
        ):
            return url
    except ValueError:
        pass
    raise DeploymentError("Use a Tailscale HTTPS origin for WEB_ORIGIN.")


def deployment_origin(saved: dict[str, str], port: int, updates: dict[str, str]) -> str:
    origin = saved["WEB_ORIGIN"]
    hostname = urlsplit(validate_origin(origin)).hostname if origin else None
    if not hostname or not saved["TAILSCALE_IDENTITIES"]:
        status = json.loads(
            run(executable("tailscale"), "status", "--json", capture=True)
        )
        node = status.get("Self") or {}
        hostname = (node.get("DNSName") or "").rstrip(".")
        if not saved["TAILSCALE_IDENTITIES"]:
            login = (
                (status.get("User") or {})
                .get(str(node.get("UserID")), {})
                .get("LoginName")
            )
            if not login or node.get("Tags"):
                raise DeploymentError(
                    "Use an owner-signed-in Tailscale node or set TAILSCALE_IDENTITIES."
                )
            updates["TAILSCALE_IDENTITIES"] = json.dumps(
                {login: {"user_id": "owner", "tenant_id": "personal"}}
            )
    return validate_origin(f"https://{hostname}" + (f":{port}" if port != 443 else ""))


def provision(doppler: Doppler, port: int) -> dict[str, str]:
    provider_key = os.environ.get("MAC_MINI_PROVIDER_KEY", "OPENAI_API_KEY")
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", provider_key):
        raise DeploymentError(
            "Set MAC_MINI_PROVIDER_KEY to the provider credential name."
        )
    example_agents = str(REPO / "examples/counter/agents")
    defaults = {
        "HARNESS_AGENTS_DIR": example_agents,
        "HARNESS_AGENT": "lead",
        "HARNESS_TOOL_MODULES": "examples.counter.demo",
        "HARNESS_MODEL": "openai:gpt-4.1-mini",
        "POSTGRES_PASSWORD": secrets.token_urlsafe(32),
        MARKER: secrets.token_urlsafe(32),
    }
    doppler.ensure_config()
    saved = doppler.settings(
        (
            *defaults,
            "WEB_ORIGIN",
            "TAILSCALE_IDENTITIES",
            "HARNESS_CODE_VERSION",
            provider_key,
        )
    )
    if saved["HARNESS_AGENTS_DIR"] not in ("", example_agents):
        defaults.pop("HARNESS_AGENT")
        defaults.pop("HARNESS_TOOL_MODULES")
        if not saved["HARNESS_AGENT"]:
            raise DeploymentError(
                "Set HARNESS_AGENT for the custom HARNESS_AGENTS_DIR."
            )
    updates = {key: value for key, value in defaults.items() if not saved[key]}
    version = run(executable("git"), "rev-parse", "HEAD", capture=True).strip()
    origin = deployment_origin(saved, port, updates)
    if saved["HARNESS_CODE_VERSION"] != version:
        updates["HARNESS_CODE_VERSION"] = version
    if saved["WEB_ORIGIN"] != origin:
        updates["WEB_ORIGIN"] = origin
    for key, value in updates.items():
        doppler.set(key, value)
    if not saved[provider_key]:
        raise DeploymentError(
            f"Missing owner-supplied Doppler settings: {provider_key}."
        )
    return saved | updates


def serve_config() -> dict:
    return (
        json.loads(
            run(executable("tailscale"), "serve", "status", "--json", capture=True)
        )
        or {}
    )


def require_free_ingress(config: dict, port: int) -> None:
    if (
        str(port) in (config.get("TCP") or {})
        or any(host.endswith(f":{port}") for host in (config.get("Web") or {}))
        or any(
            host.endswith(f":{port}") and allowed
            for host, allowed in (config.get("AllowFunnel") or {}).items()
        )
    ):
        raise DeploymentError(
            f"Tailscale port {port} is already in use. Set MAC_MINI_HTTPS_PORT."
        )
    for foreground in (config.get("Foreground") or {}).values():
        require_free_ingress(foreground, port)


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

    def start_job(self, role: str, doppler: Doppler, ports: Ports, node: str) -> None:
        args = (sys.executable, "-m", MODULE, role, str(self.root))
        only = ""
        if role == "web":
            args += (node,)
            only = f"WEB_ORIGIN,{MARKER},HARNESS_AGENT"
        job = {
            "Label": self.label(role),
            "ProgramArguments": list(doppler.command(*args, only=only)),
            "WorkingDirectory": str(REPO),
            "EnvironmentVariables": {
                "PATH": os.pathsep.join((str(Path(node).parent), os.environ["PATH"])),
                "HOME": str(Path.home()),
                **ports.env(),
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
        run(LAUNCHCTL, "bootstrap", self.domain, str(self.plist(role)), capture=True)

    def wait(self, ports: Ports, target: str) -> None:
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            if self.ready(ports) and reachable(target + "/healthz", WEB_HEALTH):
                return
            time.sleep(0.5)
        raise DeploymentError(
            f"Services did not become ready. See logs in {self.root}."
        )

    def ready(self, ports: Ports) -> bool:
        return (
            all(
                "state = running" in launchctl_state(self.service(role))
                for role in ROLES
            )
            and reachable(f"http://{LOOPBACK}:{ports.server}/healthz", SERVER_HEALTH)
            and reachable(f"http://{LOOPBACK}:{ports.web}/healthz", WEB_HEALTH)
        )

    def install(self) -> None:
        if not launchctl_state(self.domain):
            raise DeploymentError("Run install from the Mac's signed-in user session.")
        if self.state.exists() or any(
            self.plist(role).exists() or launchctl_state(self.service(role))
            for role in ROLES
        ):
            raise DeploymentError("Uninstall this profile before installing again.")
        ports = Ports.from_env()
        for role in ("server", "web", "https"):
            port = getattr(ports, role)
            try:
                with socket.socket() as listener:
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    listener.bind((LOOPBACK, port))
            except OSError:
                raise DeploymentError(
                    f"Port {port} is unavailable. Set {Ports.setting(role)}."
                ) from None
        require_free_ingress(serve_config(), ports.https)
        if not (WEB / ".next/BUILD_ID").is_file():
            raise DeploymentError(
                "Build the web app before installing (see the setup guide)."
            )
        node = node22()
        compose = self.compose()
        doppler = Doppler()
        settings = provision(doppler, ports.https)
        target = backend_target(ports.web, settings[MARKER])
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.stat().st_mode & 0o077:
            raise DeploymentError("The profile directory must be private (chmod 700).")
        self.agents.mkdir(parents=True, exist_ok=True)
        # Record ownership before publishing so rollback can identify the route
        # without persisting the private target.
        with self.state.open("x") as stream:
            json.dump(
                {
                    "label": self.prefix,
                    "ports": vars(ports),
                    "origin": settings["WEB_ORIGIN"],
                    "target_hash": sha256(target.encode()).hexdigest(),
                },
                stream,
            )
        try:
            try:
                run(
                    *compose,
                    "up",
                    "--wait",
                    "--wait-timeout",
                    "60",
                    capture=True,
                    env=os.environ
                    | ports.env()
                    | {"POSTGRES_PASSWORD": settings["POSTGRES_PASSWORD"]},
                )
            except DeploymentError:
                raise DeploymentError(
                    f"Postgres could not start. Check Docker and database port {ports.database}. "
                    "Set MAC_MINI_DATABASE_PORT if it is already in use."
                ) from None
            for role in ROLES:
                self.start_job(role, doppler, ports, node)
            self.wait(ports, target)
            require_free_ingress(serve_config(), ports.https)
            run(
                executable("tailscale"),
                "serve",
                "--bg",
                "--yes",
                f"--https={ports.https}",
                target,
                capture=True,
            )
        except Exception, KeyboardInterrupt:
            self.uninstall()
            raise
        print(f"Installed {self.prefix}. Logs are in {self.root}.")

    def read_state(self) -> dict:
        state = json.loads(self.state.read_text())
        if state["label"] != self.prefix:
            raise DeploymentError(
                "The launchd label prefix does not match this profile."
            )
        return state

    def owned_ingress(self, state: dict, config: dict) -> tuple[str, bool]:
        origin = urlsplit(state["origin"])
        host = f"{origin.hostname}:{origin.port or 443}"
        proxy = (
            (config.get("Web") or {})
            .get(host, {})
            .get("Handlers", {})
            .get("/", {})
            .get("Proxy")
        )
        return host, bool(
            proxy and sha256(proxy.encode()).hexdigest() == state["target_hash"]
        )

    def check(self) -> None:
        if not self.state.exists():
            raise DeploymentError("Install the Mac mini profile before checking it.")
        state = self.read_state()
        if "target_hash" not in state:
            raise DeploymentError(
                "Reinstall the profile before checking it with this release."
            )
        ports = Ports(**state["ports"])
        if not self.ready(ports):
            raise DeploymentError(f"Services are unavailable. See logs in {self.root}.")
        config = serve_config()
        host, owned = self.owned_ingress(state, config)
        if (
            not owned
            or not (config.get("TCP") or {}).get(str(ports.https), {}).get("HTTPS")
            or (config.get("AllowFunnel") or {}).get(host)
        ):
            raise DeploymentError(
                "The private Serve route is missing, reassigned or public."
            )
        probe(state["origin"], off_tailnet=False)
        print("Both services are ready and the Serve route is private.")

    def uninstall(self) -> None:
        if not self.state.exists():
            return
        state = self.read_state()
        ports = Ports(**state.get("ports", {}))
        if "target_hash" in state:
            _, owned = self.owned_ingress(state, serve_config())
            if owned:
                run(
                    executable("tailscale"),
                    "serve",
                    "--bg",
                    f"--https={ports.https}",
                    "--set-path=/",
                    "off",
                    capture=True,
                )
        elif state.get("published"):
            print("Inspect the legacy Serve route separately before reusing its port.")
        for role in reversed(ROLES):
            service = self.service(role)
            if launchctl_state(service):
                run(LAUNCHCTL, "bootout", service, capture=True)
                deadline = time.monotonic() + 15
                while launchctl_state(service):
                    if time.monotonic() >= deadline:
                        raise DeploymentError(f"launchd has not removed {service}.")
                    time.sleep(0.2)
            self.plist(role).unlink(missing_ok=True)
        run(*self.compose(), "down", env=os.environ | ports.env(), capture=True)
        self.state.unlink()


def serve_web(node: str) -> None:
    ports = Ports.from_env()
    backend_target(ports.web, os.environ.get(MARKER, ""))
    validate_origin(os.environ["WEB_ORIGIN"])
    os.environ.update(
        NODE_ENV="production",
        WEB_SIGN_IN="tailscale",
        PORT=str(ports.web),
        HARNESS_URL=f"http://{LOOPBACK}:{ports.server}",
    )
    os.chdir(WEB)
    os.execv(node, (node, "server.mjs"))


def probe(url: str, *, off_tailnet: bool) -> None:
    origin = validate_origin(url)
    try:
        with FETCH.open(origin + "/healthz", timeout=8) as response:
            if not off_tailnet and has_health(response, WEB_HEALTH):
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
    if off_tailnet:
        raise DeploymentError("The endpoint was reachable from outside the tailnet.")
    raise DeploymentError("The endpoint did not return Agent Harness web health.")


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
            if not args.label_prefix:
                parser.error("Provide the pinned Node.js executable.")
            serve_web(args.label_prefix)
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
            else:
                profile.check()
    except (DeploymentError, OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()

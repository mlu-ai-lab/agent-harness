# Choosing a sandbox backend

The `sandbox:` block in an agent file enables `run_command` in a sandbox of its own for each run. Docker is the default. Set `backend: e2b` for a hosted sandbox or `backend: os` for native isolation on the machine running the worker. Agents and delegates that share a run must agree on sandbox settings apart from the idle timeout.

| Backend | Isolation | Startup and setup | Network | Crash recovery |
| --- | --- | --- | --- | --- |
| Docker | A container with a separate filesystem and process namespace shares the Docker host's kernel. | Starts a local container. An uncached image first needs a pull. Install Docker and make its daemon available to the worker. Set `image` to choose the tools. | Off by default. `network: true` enables container networking and requires approval for each command. | Reattaches to the named container if it still exists on the Docker host. |
| E2B | A hosted microVM separates execution from the harness machine and provides a guest kernel. | Starts a remote sandbox through E2B. Install the `sandbox` extra, configure `E2B_API_KEY` through Doppler, and optionally set `image` to choose an E2B template. | Off by default. `network: true` enables internet access and requires approval for each command. | Reattaches by sandbox metadata while the hosted sandbox is still alive. |
| OS-level | Seatbelt on macOS or bubblewrap and seccomp on Linux restrict native processes to a private scratch folder and the system tools they need. Commands share the worker's operating system. | Starts from local tools without a container image or a remote sandbox. Install the pinned optional Anthropic sandbox-runtime CLI on each worker. | Off by default. With `network: true`, only destinations on `allowed_domains` are reachable through the runtime proxy, and each command requires approval. | Reattaches to the private scratch folder if it still exists on the worker. |

Docker containers share a kernel. A separate guest kernel gives E2B a stronger isolation boundary. [Docker isolation](https://docs.docker.com/learn/content/what-is-a-container/) · [E2B sandbox lifecycle](https://docs.e2b.dev/sandbox)

If a sandbox is gone, the harness creates a replacement and replays the finished contained commands from the run's sandbox log. It reports exit code changes before the next command runs. A command interrupted by the crash has an unknown outcome. Commands approved for network access are never replayed. [ADR 0096](../adr/0096-contained-risk-and-the-run-sandbox.md)

## Set up the OS-level backend

Install Node.js and npm on the worker. CI uses Node.js 22.23.5. On macOS, install ripgrep and verify Seatbelt is available.

    brew install ripgrep
    test -x /usr/bin/sandbox-exec
    npm install -g @anthropic-ai/sandbox-runtime@0.0.81

On Debian or Ubuntu, install bubblewrap, socat, and ripgrep. The worker must be allowed to create the user namespaces bubblewrap needs.

    sudo apt-get install bubblewrap socat ripgrep
    npm install -g @anthropic-ai/sandbox-runtime@0.0.81

Make `srt` and the prerequisite tools available on the worker's `PATH`. If the sandbox fails to start, the run stops with an error identifying the missing runtime or platform support. [Anthropic sandbox-runtime 0.0.81](https://github.com/anthropics/sandbox-runtime/tree/v0.0.81) · [ADR 0264](../adr/0264-stop-if-the-os-level-sandbox-cannot-start.md)

## Configure an agent

Add this to the agent file's YAML front matter for private scratch with network access off.

    sandbox:
      backend: os

To allow a destination, turn on network approvals and list the domains the runtime proxy may reach.

    sandbox:
      backend: os
      network: true
      allowed_domains:
        - api.example.com:443

The list defaults to empty, which keeps all destinations blocked even if `network` is enabled. Entries can name a host, use a wildcard such as `*.example.com` for subdomains, or include a port. Use a client that honors the runtime's proxy settings. With auditing enabled, a domain refused by the proxy produces a `sandbox_network` entry with outcome `refused`, the domain, and the run identity. [ADR 0263](../adr/0263-deny-sandbox-network-access-by-default.md)

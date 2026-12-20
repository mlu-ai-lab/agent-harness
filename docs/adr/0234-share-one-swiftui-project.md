# 0234 · Share one SwiftUI project across Mac and iPhone

Status: proposed for Mi’s review (F2, 20 December 2026).

Use one SwiftUI multiplatform project with macOS and iOS targets. Its main view is Apple's web view at the configured server address. The app provides native address settings, an unreachable-server screen, push registration and routing from notification taps to runs. Build both targets and run their UI tests on a macOS runner, using the simulator for iOS.

Reason: Shared project structure keeps the shells aligned and gives later native screens a place to grow.

Tickets: [#435](https://github.com/mlu-ai-lab/agent-harness/issues/435), [#439](https://github.com/mlu-ai-lab/agent-harness/issues/439), [#440](https://github.com/mlu-ai-lab/agent-harness/issues/440), [#441](https://github.com/mlu-ai-lab/agent-harness/issues/441).

# 0236 · Sign with the owner's paid Apple developer account and use TestFlight

Status: proposed for Mi’s review (F2, 20 December 2026).

The owner enrols in the paid Apple Developer Program. Sign the Mac app and distribute the iPhone app through TestFlight under that account. Local and CI builds can run unsigned before enrolment. Signing and real push wait for enrolment, and signing settings stay outside the repository.

Reason: The owner can install the iPhone app without weekly reinstalls and open a signed Mac app.

Tickets: [#435](https://github.com/mlu-ai-lab/agent-harness/issues/435), [#439](https://github.com/mlu-ai-lab/agent-harness/issues/439), [#440](https://github.com/mlu-ai-lab/agent-harness/issues/440), [#441](https://github.com/mlu-ai-lab/agent-harness/issues/441).

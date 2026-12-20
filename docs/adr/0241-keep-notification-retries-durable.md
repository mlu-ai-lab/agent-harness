# 0241 · Keep notification retries durable

Status: accepted for F2.5 (#441), refining ADR 0235.

The notification add-on follows committed run events. In one local transaction it records the intended sends and advances its outbox cursor. Device registration uses the authenticated caller's tenant and user. The add-on selects devices for the run requester and skips events from before that device registered.

A send has one durable identity per run event, kind and device. Send records expire with their runs under the existing retention policy. Record the sender's successful return before handling the next send. A restart skips recorded successes and retries failed or unknown outcomes using the same identity. The fake sender durably accepts an identity once and the crash tests verify that retries neither repeat nor drop an accepted notification.

Apple Push Notification service is best effort. The adapter sends the same APNs request and collapse IDs on every attempt. Apple uses the request ID for tracking and the collapse ID to merge repeats. A crash after APNs accepts a request but before the harness records its success can lead to another request, and receipt on the device remains subject to Apple's delivery behavior. [Apple's APNs documentation](https://developer.apple.com/documentation/usernotifications/sending-notification-requests-to-apns)

Reason: The harness can recover its own send records, and a stable identity lets the sender collapse an uncertain retry.

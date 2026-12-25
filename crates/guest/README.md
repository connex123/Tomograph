# Local guest lifecycle harness

Run `cargo test --locked -p tomo-guest` on Linux. Each test uses connected Unix sockets. A single worker handles one request per stream with a 2048-byte cap in each direction and a two-second I/O budget. The private JSON codec exercises local logic only. There is no TCP endpoint or command execution.

The trusted harness calls configure with the controller's current lease. The first accepted Bind enables Hello. On fork or wake invalidate inherited state, advance the generation above the inherited floor and issue a fresh nonce. For cold restart the controller persists the generation floor and issues a new lease. This worker remembers only its last incarnation. The controller must serialize lifecycle transitions, authenticate the channel, generate distinct nonces, match replies to outstanding requests, and retire each request exactly once. A missed hook can leave cloned state usable locally, so the controller must apply its own current lease check.

These tests cover part of G3-01 and G3-02. Live qualification still requires a release-matched Virtax guest service adapter, actual init hooks, controller routing, restart durability, and independent sibling-isolation checks. A nonce does not attest guest integrity.

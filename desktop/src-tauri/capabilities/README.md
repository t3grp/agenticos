# Desktop capabilities

`claude-auth.json` and `claude-runtime.json` grant PTY input, output, and
terminal controls only to their packaged local windows. They stay separate
from the remote console capability so a hosted page cannot read or control
the private Claude Code process. The native commands also verify the calling
window label; do not broaden these grants to the console. The main console gets
only a start-authorization command for the exact pending session and selected
folder. The local terminal waits for that authorization before starting the
CLI; cancellation removes the pending session and releases the wait without
launching it.

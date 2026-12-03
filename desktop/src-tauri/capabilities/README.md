# Desktop capabilities

`claude-auth.json` and `claude-runtime.json` grant PTY input, output, and
terminal controls only to their packaged local windows. They stay separate
from the remote console capability so a hosted page cannot read PTY output or
send terminal input. The native commands also verify the calling window label;
do not broaden the local input and output grants to the console. The local
terminal uses the start command only to announce that its output listener is
ready, then waits. The main console may start the exact pending session only after it has
rechecked the selected conversation and full-access folder; native code repeats
the conversation, folder, and grant checks immediately before spawning the CLI.
Cancellation removes the pending session and releases either wait without
launching it.

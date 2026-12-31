# Connect to Chrome on your Mac

Use an SSH tunnel to let this box control your Mac's existing Chrome session,
including accounts already signed in. Chrome stays on your Mac; `agent-browser`
runs on this box and connects through the tunnel.

You need Chrome 144 or later on your Mac, SSH access from your Mac to this box,
and `agent-browser` on this box. Browser activity remains subject to
[the project instructions](../AGENTS.md).

## Enable debugging on your Mac

In the Chrome profile you want to share, open
`chrome://inspect/#remote-debugging` and enable remote debugging. Leave Chrome
running. Chrome will ask you to allow the connection when the agent attaches.

This feature supports an existing signed-in browser session. See
[Chrome's connection guide](https://developer.chrome.com/blog/chrome-devtools-mcp-debug-your-browser-session).

In a terminal on your Mac, read the connection details:

```bash
cat "$HOME/Library/Application Support/Google/Chrome/DevToolsActivePort"
```

The first line is Chrome's debugging port. The second is its WebSocket path,
including the leading slash, such as `/devtools/browser/EXAMPLE-ID`. Keep both
values available for the following steps; do not commit your live connection
details to the repository.

If the file is missing, confirm remote debugging is enabled. The path above is
for standard Google Chrome; another Chrome channel or a custom user data
directory uses a different location.

## Start the SSH tunnel from your Mac

Replace `CHROME_PORT` with the first line from the file, and `BOX_USER@BOX_HOST`
with the SSH user and hostname or alias you normally use for this box:

```bash
ssh -NT -o ExitOnForwardFailure=yes \
  -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
  -R 127.0.0.1:9222:127.0.0.1:CHROME_PORT \
  BOX_USER@BOX_HOST
```

Leave this command running. It forwards connections to port `9222` on this box
through SSH to Chrome's debugging port on your Mac. The requested listener is
bound to localhost. The server's SSH `GatewayPorts` must be `no` or
`clientspecified` to honor that binding; `yes` forces a wildcard listener, which
exposes full control of your Chrome to anyone who can reach the box. Check with
`ss -ltn 'sport = :9222'` that it listens only on `127.0.0.1`. The keepalive options keep an idle connection active and make the Mac's SSH
client exit after three unanswered checks; they do not keep a sleeping or
disconnected laptop reachable.

If SSH reports that remote port forwarding failed, check whether port `9222` on
this box is already occupied or your SSH server disallows forwarding. If you
choose a different listening port, use it in the next step too.

## Connect from this box

Replace `SECOND_LINE` below with the entire second line of `DevToolsActivePort`,
including its leading slash, and remove the angle brackets:

```bash
agent-browser --session laptop --pin-tab \
  --cdp 'ws://127.0.0.1:9222<SECOND_LINE>' \
  tab list
```

For example, the resulting URL would have the form
`ws://127.0.0.1:9222/devtools/browser/EXAMPLE-ID`.

Accept Chrome's connection prompt on your Mac. If the command times out while
you are approving, accept the prompt and retry. A successful `tab list` verifies
the connection.

Use the same named session for subsequent commands. `--pin-tab` binds automation
to its own tab; keep work in that tab to avoid navigating the user's other tabs.
See [agent-browser's CDP documentation](https://agent-browser.dev/cdp-mode) for
WebSocket connections and tab pinning.

The tunnel and browser must both remain available. If Chrome restarts, read
`DevToolsActivePort` again and update the tunnel and connection URL because the
port or WebSocket path may have changed.

## Recover a stale tunnel

No separate proxy service is needed on this box: the SSH session owns the reverse
forward. If reconnecting reports that port `9222` is occupied, inspect its owner:

```bash
sudo ss -ltnp 'sport = :9222'
sudo ps -p TUNNEL_PID -o pid,ppid,user,comm,args
sudo systemctl show ssh.service -p MainPID --value
```

First stop the old tunnel from its Mac terminal if possible. Otherwise, after
confirming `TUNNEL_PID` is the user's forwarding session and differs from the main
SSH service PID, terminate only that session with `sudo kill -TERM TUNNEL_PID`.
This disconnects that session; it does not restart the SSH service. Verify that
port `9222` is free, read Chrome's current debugging port/path on the Mac, and
start the tunnel again. `ExitOnForwardFailure` detects listener setup failures,
not a later failure to reach Chrome through an established listener.

## Disconnect

Press `Ctrl+C` in the Mac terminal running SSH to stop forwarding. Disable remote
debugging in Chrome when finished. This closes access through the tunnel while
leaving your normal Chrome session available.

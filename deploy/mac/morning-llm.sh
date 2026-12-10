#!/bin/bash
# Morning LLM window: start llama-server, keep the Mac awake, stop the server afterwards.
# Run at 05:06 by com.morningpaper.llama-server.plist; install as ~/bin/morning-llm.sh.
# If a llama-server is already running (started by hand), the new one fails to bind the port
# and exits; the Mac is still kept awake and the running server is left alone.
# MORNING_LLM_SECONDS overrides the window (default one hour).

DURATION="${MORNING_LLM_SECONDS:-3600}"

"$HOME/bin/start-llama-server.sh" --host 0.0.0.0 &
server=$!

stop() {
  kill "$server" 2>/dev/null
  wait "$server" 2>/dev/null
}
trap 'stop; exit 0' TERM INT

echo "$(date): morning LLM window for ${DURATION}s (server pid $server)"
/usr/bin/caffeinate -i -s -t "$DURATION" &
wait $!
stop
echo "$(date): window over, llama-server stopped"

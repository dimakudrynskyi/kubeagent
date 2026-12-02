#!/usr/bin/env bash
# Run the experiment runner on the k3s server instead of the laptop (ADR-004): long matrices must not
# depend on the operator's laptop staying awake and on an ISP that rotates IPs.
#
# Usage (from app/, with ../.env loaded):
#   bash infra/scripts/remote-runner.sh sync [--allow-dirty]  # copy workspace + new raw results, install uv, env
#   bash infra/scripts/remote-runner.sh start <args>    # e.g. start matrix --experiment prelim-localizer --runs 3
#   bash infra/scripts/remote-runner.sh status          # process + last progress lines
#   bash infra/scripts/remote-runner.sh pull            # copy raw results back (append-only, never overwrites)
#   bash infra/scripts/remote-runner.sh stop            # SIGTERM to the runner; waits for its cleanup (<= 15 min)
#   bash infra/scripts/remote-runner.sh kill-switch on|off|status [reason]   # the actuator's kill switch
#   bash infra/scripts/remote-runner.sh actuator-start  # actuator on the server (127.0.0.1:8011, sqlite, actuator-rw)
#   bash infra/scripts/remote-runner.sh actuator-status
#   bash infra/scripts/remote-runner.sh actuator-stop
#   bash infra/scripts/remote-runner.sh tailscale-up    # join the tailnet (ADR-002: Ollama on the PC); prints a login URL once
#   bash infra/scripts/remote-runner.sh tailscale-status
#
# Stage 3 matrices run on the server too: the in-process brain and the cleanup undo talk to the
# actuator at 127.0.0.1:8011 there, so `start` refuses a run/matrix that needs it while it is not
# healthy. Secrets (actuator tokens, LLM keys) go from ../.env to the server's .env through a heredoc
# on stdin (never on a command line, never echoed); the file is chmod 600.
#
# Code version (C1): the server gets app/ only (no .git), so `sync` writes app/.git-commit (JSON:
# commit, dirty, sha256 of `git diff HEAD --stat -- .`) from the local checkout and refuses a dirty
# app/ tree unless --allow-dirty; the runner records it in every record (`versions.git_commit`,
# `versions.git_dirty`) and `runner matrix` refuses an unknown or dirty version unless --allow-dirty.
#
# Mutable server state (results/raw/.budget — the LLM spend ledger; results/raw/.active — active
# faults, last cleanup, runner.lock) is never overwritten from the laptop: `sync` excludes it and
# copies records with --ignore-existing; `pull` mirrors it into results/raw/.server-state/ (read-only
# copy for inspection) instead of overwriting the local state. `sync` refuses while a runner runs.
set -euo pipefail

TF="${TF:-tofu}"
IP="$(cd infra/terraform/aws && "$TF" output -raw server_public_ip)"
SSH=(ssh -i "$HOME/.ssh/kpi-thesis" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=15 "ubuntu@$IP")
RSYNC_SSH="ssh -i $HOME/.ssh/kpi-thesis -o IdentitiesOnly=yes -o BatchMode=yes"
REMOTE=/home/ubuntu/kpi
# The Python runner process (console script in the venv), never the `uv run` wrapper around it.
RUNNER_PAT='/\.venv/bin/python[0-9.]* .*/\.venv/bin/runner (matrix|run)( |$)'
LOCK="$REMOTE/results/raw/.active/runner.lock"
UNIT=rcagent-actuator.service
STOP_WAIT_S=900  # cleanup: undo + rollout settle (<= 300 s) + health (<= 600 s, ADR-027)

cmd="${1:-status}"; shift || true

# Does `runner <args>` need the actuator? run / matrix do, except configuration (a) only and --plan-only.
needs_actuator() {
  case "${1:-}" in run|matrix) ;; *) return 1 ;; esac
  local args=" $* " only_a=' --configurations?[= ]a '
  [[ "$args" == *" --plan-only "* ]] && return 1
  [[ "$args" =~ $only_a ]] && return 1
  [[ "$1" == run && "$args" != *" --configuration"* ]] && return 1
  return 0
}

actuator_healthy() {
  "${SSH[@]}" "curl -fsS -m 3 http://127.0.0.1:8011/health >/dev/null 2>&1"
}

# Is a runner process alive on the server, or is the runner lock held? (prints what it found)
runner_busy() {
  "${SSH[@]}" "pids=\$(pgrep -f '$RUNNER_PAT' || true); if [ -n \"\$pids\" ]; then ps -o pid=,etime=,args= -p \$(echo \$pids | tr ' ' ,); exit 0; fi; if [ -e $LOCK ] && ! flock -n $LOCK true; then echo \"runner.lock held: \$(cat $LOCK)\"; exit 0; fi; exit 1"
}

# User-level systemd on the server (with lingering, so the unit survives the SSH session).
SYSTEMD_ENV='export XDG_RUNTIME_DIR=/run/user/$(id -u)'

case "$cmd" in
  sync)
    allow_dirty=0
    [[ "${1:-}" == "--allow-dirty" ]] && allow_dirty=1
    if busy="$(runner_busy)"; then
      echo "refusing to sync: a runner is running on the server (it has its modules loaded, but its" >&2
      echo "results and state would be mixed with new code):" >&2
      echo "$busy" >&2
      exit 1
    fi
    commit="$(git rev-parse --short HEAD)"
    status="$(git status --porcelain -- .)"
    stat_sha="$(git diff HEAD --stat -- . | shasum -a 256 | cut -d' ' -f1)"
    dirty=false
    if [[ -n "$status" ]]; then
      dirty=true
      if [[ $allow_dirty -eq 0 ]]; then
        echo "refusing to sync a dirty app/ tree (commit $commit + uncommitted changes):" >&2
        echo "$status" | head -20 >&2
        echo "commit first, or pass --allow-dirty (recorded as versions.git_dirty=true)" >&2
        exit 1
      fi
      echo "WARNING: syncing a dirty tree (--allow-dirty): records will carry git_dirty=true" >&2
    fi
    printf '{"commit": "%s", "dirty": %s, "diff_stat_sha256": "%s", "t": "%s"}\n' \
      "$commit" "$dirty" "$stat_sha" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > .git-commit
    echo "code version: $commit dirty=$dirty"
    "${SSH[@]}" "mkdir -p $REMOTE/app $REMOTE/results/raw $REMOTE/app/infra/kubeconfigs $REMOTE/app/.runner-logs"
    rsync -az --delete -e "$RSYNC_SSH" \
      --exclude '.venv' --exclude 'node_modules' --exclude 'ui/dist' --exclude '.runner-logs' \
      --exclude '.dev' --exclude '.env*' \
      --exclude 'web/dev.sqlite3' --exclude 'web/staticfiles' --exclude 'infra/terraform/aws/.terraform' \
      --exclude '*.tfstate*' --exclude 'infra/kubeconfigs' --exclude 'infra/terraform/aws/terraform.tfvars' \
      ./ "ubuntu@$IP:$REMOTE/app/"
    # Records only, and only new ones: the server's ledger / active state are never overwritten.
    rsync -az --ignore-existing -e "$RSYNC_SSH" \
      --exclude '.budget' --exclude '.active' --exclude '.server-state' \
      ../results/raw/ "ubuntu@$IP:$REMOTE/results/raw/"
    # Service-account kubeconfigs pointing at the local API server (the EIP does not hairpin from the node).
    for f in infra/kubeconfigs/*.kubeconfig; do
      sed "s#https://$IP:6443#https://127.0.0.1:6443#" "$f" | "${SSH[@]}" "cat > $REMOTE/app/$f && chmod 600 $REMOTE/app/$f"
    done
    # Runtime env for the runner: telemetry through the node-local Traefik (/etc/hosts → 127.0.0.1).
    # Values are shell-quoted (%q) so the server can `. ../.env` them safely; they travel on stdin only.
    {
      printf '%s=%q\n' \
        PROMETHEUS_URL "${PROMETHEUS_URL}" \
        JAEGER_URL "${JAEGER_URL}" \
        INGRESS_USER "${INGRESS_USER}" \
        INGRESS_PASSWORD "${INGRESS_PASSWORD}" \
        RESULTS_DIR "$REMOTE/results" \
        ACTUATOR_URL "http://127.0.0.1:8011" \
        ACTUATOR_TOKEN "${ACTUATOR_TOKEN:-}" \
        ACTUATOR_READ_TOKEN "${ACTUATOR_READ_TOKEN:-}" \
        ANTHROPIC_API_KEY "${ANTHROPIC_API_KEY:-}" \
        GOOGLE_API_KEY "${GOOGLE_API_KEY:-}" \
        OLLAMA_HOST "${OLLAMA_HOST:-}" \
        RUNNER_BRAIN_DB "$REMOTE/app/.dev/runner-brain.db"
    } | "${SSH[@]}" "umask 077 && cat > $REMOTE/.env && chmod 600 $REMOTE/.env"
    # Ingress basic-auth for the readiness probe as a netrc file (never on a curl command line).
    printf 'machine %s login %s password %s\n' "prometheus.$IP.nip.io" "${INGRESS_USER}" "${INGRESS_PASSWORD}" \
      | "${SSH[@]}" "umask 077 && cat > $REMOTE/.netrc-ingress && chmod 600 $REMOTE/.netrc-ingress"
    "${SSH[@]}" bash -s <<EOF
set -e
grep -q 'prometheus.$IP.nip.io' /etc/hosts || echo "127.0.0.1 prometheus.$IP.nip.io jaeger.$IP.nip.io grafana.$IP.nip.io shop.$IP.nip.io" | sudo tee -a /etc/hosts >/dev/null
command -v \$HOME/.local/bin/uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null 2>&1
cd $REMOTE/app && mkdir -p .dev && \$HOME/.local/bin/uv sync --frozen --no-dev --package rcagent-runner --package rcagent-actuator >/dev/null 2>&1 && echo "uv sync ok (runner + brain + actuator)"
curl -s -o /dev/null -w 'traefik prometheus via /etc/hosts: %{http_code}\n' --netrc-file $REMOTE/.netrc-ingress http://prometheus.$IP.nip.io/-/ready
cd $REMOTE/app && set -a && . ../.env && set +a && \$HOME/.local/bin/uv run --no-dev runner version
echo "server code version: \$(cat $REMOTE/app/.git-commit)"
EOF
    ;;
  start)
    if busy="$(runner_busy)"; then
      echo "refusing to start: a runner is already running on the server (one runner per stand):" >&2
      echo "$busy" >&2
      exit 1
    fi
    if needs_actuator "$@" && ! actuator_healthy; then
      echo "refusing to start: '$*' needs the actuator, which is not healthy on the server" >&2
      echo "run: bash infra/scripts/remote-runner.sh actuator-start" >&2
      exit 1
    fi
    log="$REMOTE/app/.runner-logs/remote-$(date -u +%Y%m%dT%H%M%SZ).log"
    "${SSH[@]}" "cd $REMOTE/app && set -a && . ../.env && set +a && nohup \$HOME/.local/bin/uv run --no-dev runner $* > $log 2>&1 < /dev/null & echo started; sleep 3; pgrep -fa '$RUNNER_PAT' | head -2; echo log: $log"
    ;;
  status)
    "${SSH[@]}" "pgrep -fa '$RUNNER_PAT' | head -3 || echo 'no runner process'; log=\$(ls -t $REMOTE/app/.runner-logs/remote-*.log 2>/dev/null | head -1); echo \"log: \$log\"; [ -n \"\$log\" ] && grep -E '^\[[0-9]+/[0-9]+\]|    -> |matrix done|CRASHED|HALT|REFUSED' \"\$log\" | tail -6; ls $REMOTE/results/raw/.active/ 2>/dev/null"
    ;;
  pull)
    # Records: append-only (never overwrites a local file); the server's mutable state goes to a
    # separate mirror, never over the local results/raw/.budget and results/raw/.active.
    rsync -az --ignore-existing -e "$RSYNC_SSH" \
      --exclude '.budget' --exclude '.active' --exclude '.server-state' \
      "ubuntu@$IP:$REMOTE/results/raw/" ../results/raw/
    mkdir -p ../results/raw/.server-state
    for d in .budget .active; do
      rsync -az --delete -e "$RSYNC_SSH" "ubuntu@$IP:$REMOTE/results/raw/$d/" "../results/raw/.server-state/$d/" 2>/dev/null \
        || echo "no $d on the server"
    done
    rsync -az -e "$RSYNC_SSH" "ubuntu@$IP:$REMOTE/app/.runner-logs/" .runner-logs/remote/
    echo "pulled raw results and logs; server state mirrored in results/raw/.server-state/"
    ;;
  stop)
    # SIGTERM to the Python runner only (not uv): its first signal unwinds into the incident's
    # cleanup, later signals are ignored (cli._sigterm_to_exit). Wait for it to exit.
    "${SSH[@]}" bash -s <<EOF
pids=\$(pgrep -f '$RUNNER_PAT' || true)
if [ -z "\$pids" ]; then echo "no runner process"; exit 0; fi
echo "SIGTERM -> \$pids (the current incident is cleaned up before exit; waiting up to $STOP_WAIT_S s)"
kill -TERM \$pids
log=\$(ls -t $REMOTE/app/.runner-logs/remote-*.log 2>/dev/null | head -1)
for i in \$(seq 1 $((STOP_WAIT_S / 5))); do
  sleep 5
  alive=""
  for p in \$pids; do kill -0 \$p 2>/dev/null && alive="\$alive \$p"; done
  if [ -z "\$alive" ]; then echo "runner exited after \$((i * 5)) s"; [ -n "\$log" ] && tail -3 "\$log"; exit 0; fi
  if [ \$((i % 6)) -eq 0 ]; then echo "  still cleaning up (\$((i * 5)) s): \$( [ -n "\$log" ] && tail -1 "\$log" | cut -c1-160 )"; fi
done
echo "runner still running after $STOP_WAIT_S s (pids:\$alive); inspect the log: \$log" >&2
exit 1
EOF
    ;;
  kill-switch)
    # The UI kill switch is not reachable during a remote matrix (the actuator listens on the
    # server's 127.0.0.1 only): this is the remote path. The token is read from the server .env and
    # handed to curl as a header file (never on argv); the JSON body travels on stdin.
    sub="${1:-status}"; shift || true
    reason="${*:-remote-runner.sh kill-switch $sub}"
    case "$sub" in
      on) enabled=true ;;
      off) enabled=false ;;
      status) enabled="" ;;
      *) echo "usage: kill-switch on|off|status [reason]" >&2; exit 2 ;;
    esac
    body=""
    if [[ -n "$enabled" ]]; then
      body="$(REASON="$reason" ENABLED="$enabled" python3 -c 'import json, os; print(json.dumps({"enabled": os.environ["ENABLED"] == "true", "reason": os.environ["REASON"], "changed_by": "remote-runner.sh"}))')"
    fi
    "${SSH[@]}" bash -s <<EOF
set -euo pipefail
set -a; . $REMOTE/.env; set +a
umask 077
hdr=\$(mktemp); trap 'rm -f "\$hdr"' EXIT
printf 'Authorization: Bearer %s\n' "\${ACTUATOR_TOKEN:?ACTUATOR_TOKEN missing in the server .env}" > "\$hdr"
if [ -z "$enabled" ]; then
  curl -sS -m 5 -H @"\$hdr" http://127.0.0.1:8011/kill-switch; echo
else
  curl -sS -m 5 -H @"\$hdr" -H 'Content-Type: application/json' --data-binary @- http://127.0.0.1:8011/kill-switch <<'JSON'
$body
JSON
  echo
fi
EOF
    ;;
  actuator-start)
    # A user-level systemd unit (Restart=always) when systemd --user is available, else nohup.
    "${SSH[@]}" bash -s <<EOF
set -e
$SYSTEMD_ENV
cd $REMOTE/app && set -a && . ../.env && set +a
if [ -z "\${ACTUATOR_TOKEN:-}" ]; then echo "ACTUATOR_TOKEN is empty in the server .env: refusing to start the actuator (run sync with it set)" >&2; exit 1; fi
mkdir -p .dev .runner-logs
if curl -fsS -m 3 http://127.0.0.1:8011/health >/dev/null 2>&1; then echo "actuator already healthy"; exit 0; fi
db=sqlite:///$REMOTE/app/.dev/actuator.db
kc=$REMOTE/app/infra/kubeconfigs/actuator-rw.kubeconfig
if (loginctl show-user \$(id -un) -p Linger 2>/dev/null | grep -q yes || sudo -n loginctl enable-linger \$(id -un)) \
   && systemctl --user show-environment >/dev/null 2>&1; then
  # systemd EnvironmentFile (mode 600) derived from the server .env: only what the actuator needs.
  umask 077
  esc() { printf '%s' "\$1" | sed 's/[\\\\"]/\\\\&/g'; }
  {
    printf 'ACTUATOR_TOKEN="%s"\n' "\$(esc "\$ACTUATOR_TOKEN")"
    printf 'ACTUATOR_READ_TOKEN="%s"\n' "\$(esc "\${ACTUATOR_READ_TOKEN:-}")"
    printf 'ACTUATOR_DB="%s"\n' "\$db"
    printf 'KUBECONFIG_ACTUATOR="%s"\n' "\$kc"
  } > $REMOTE/.env.actuator
  chmod 600 $REMOTE/.env.actuator
  mkdir -p \$HOME/.config/systemd/user
  cat > \$HOME/.config/systemd/user/$UNIT <<UNITEOF
[Unit]
Description=rcagent actuator (thesis stand)
After=network-online.target

[Service]
WorkingDirectory=$REMOTE/app
EnvironmentFile=$REMOTE/.env.actuator
ExecStart=\$HOME/.local/bin/uv run --no-dev uvicorn rcagent_actuator.app:app --host 127.0.0.1 --port 8011
Restart=always
RestartSec=5
StandardOutput=append:$REMOTE/app/.runner-logs/actuator.log
StandardError=append:$REMOTE/app/.runner-logs/actuator.log

[Install]
WantedBy=default.target
UNITEOF
  systemctl --user daemon-reload
  systemctl --user enable --now $UNIT >/dev/null
  mode="systemd --user ($UNIT, Restart=always); log: $REMOTE/app/.runner-logs/actuator.log"
else
  echo "WARNING: systemd --user not available: starting with nohup (no automatic restart)" >&2
  log=$REMOTE/app/.runner-logs/actuator-\$(date -u +%Y%m%dT%H%M%SZ).log
  ACTUATOR_DB=\$db KUBECONFIG_ACTUATOR=\$kc \\
    nohup \$HOME/.local/bin/uv run --no-dev uvicorn rcagent_actuator.app:app --host 127.0.0.1 --port 8011 > \$log 2>&1 < /dev/null &
  mode="nohup; log: \$log"
fi
for i in \$(seq 1 30); do
  if curl -fsS -m 2 http://127.0.0.1:8011/health >/dev/null 2>&1; then echo "actuator healthy (\$mode)"; exit 0; fi
  sleep 1
done
echo "actuator did not become healthy within 30 s (\$mode)" >&2
exit 1
EOF
    ;;
  actuator-status)
    "${SSH[@]}" "$SYSTEMD_ENV; systemctl --user is-active $UNIT >/dev/null 2>&1 && systemctl --user status $UNIT --no-pager 2>/dev/null | head -5 || pgrep -fa 'uvicorn rcagent_actuator.app:app' || echo 'no actuator process'; curl -sS -m 3 http://127.0.0.1:8011/health || echo 'actuator not answering'; echo"
    ;;
  actuator-stop)
    "${SSH[@]}" "$SYSTEMD_ENV; if systemctl --user is-active $UNIT >/dev/null 2>&1; then systemctl --user stop $UNIT; else pkill -TERM -f 'uvicorn rcagent_actuator.app:app' || true; fi; echo 'actuator stopped'"
    ;;
  tailscale-up)
    # The runner reaches Ollama on the operator's PC over Tailscale (ADR-002). Outbound only:
    # --shields-up refuses connections from the tailnet to the server, --accept-dns=false keeps
    # /etc/resolv.conf (CoreDNS forwards to it), no Tailscale SSH. The first run prints a login URL
    # that the operator opens in their own browser - or, with TS_AUTHKEY set locally, the auth key
    # travels on stdin to a 0600 file that is removed right after `tailscale up` (never in argv).
    "${SSH[@]}" "command -v tailscale >/dev/null || curl -fsSL https://tailscale.com/install.sh | sh >/dev/null; sudo systemctl enable --now tailscaled >/dev/null"
    key_flag=""
    if [[ -n "${TS_AUTHKEY:-}" ]]; then
      printf '%s' "$TS_AUTHKEY" | "${SSH[@]}" "umask 077 && cat > \$HOME/.ts-authkey"
      key_flag='--auth-key=file:/home/ubuntu/.ts-authkey'
    fi
    "${SSH[@]}" bash -s <<EOF
set -e
sudo tailscale up --hostname=kpi-k3s-server --shields-up --accept-dns=false --accept-routes=false --timeout=30s $key_flag 2>&1 || true
rm -f \$HOME/.ts-authkey
echo "tailscale \$(tailscale version | head -1)"
sudo tailscale status 2>&1 | head -5
EOF
    ;;
  tailscale-status)
    "${SSH[@]}" "sudo tailscale status 2>&1 | head -10; tailscale ip -4 2>/dev/null || true"
    ;;
  *) echo "unknown command $cmd"; exit 2 ;;
esac

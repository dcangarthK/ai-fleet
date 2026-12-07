#!/usr/bin/env bash
# AI fleet onboarding for macOS and Linux. Copy this one file to a machine and run it:
#   ./onboard.sh                  interactive: join fleet, set up Ollama, scan, publish inventory
#   ./onboard.sh --yes            accept all defaults (installs + recommended models)
#   ./onboard.sh --models "qwen3:8b qwen3:4b"   pull these models
#   ./onboard.sh --allow-root ~/code --allow-root /srv/repos
#   ./onboard.sh --scan-only      just rescan and republish (runs hourly after onboarding)
#   ./onboard.sh --enroll --master https://<master>.<tailnet>.ts.net:8443   join: asks for the console code (hidden)
#   ./onboard.sh --enroll-file PATH --master https://...:8443   join: code read from a 0600 (or 0400) file you own
#   ./onboard.sh --remote-models  let the console install/remove Ollama models here (off by default)
# Run as your normal user; it asks for sudo when it needs it. Safe to re-run.
# To update a node, first copy a fresh onboard.sh to it (e.g. scp from the master; the tailnet policy grants your
# admin devices tcp:22), then re-run that copy. Re-running the saved ~/.ai-fleet/onboard.sh reinstalls the runner
# embedded in that old copy, so it does not update the runner.
# The program runs from main() at the very end, so `curl ... | bash -s -- ...` has read the whole script
# before anything runs, and prompts read the terminal (/dev/tty), never the piped script.
set -euo pipefail

FLEET_DIR="${FLEET_DIR:-$HOME/.ai-fleet}"
INFO_PORT=11435
SCAN_ONLY=0; YES=0; MODELS=""; ALLOW_ROOTS_SET=0; ALLOW_ROOTS=(); ENROLL=""; MASTER=""; RUNNER_TOKEN_VALUE=""
REMOTE_MODELS=0; ENROLLED=0; ENROLL_MODE=""; ENROLL_FILE=""  # ENROLL_MODE: prompt | file | argv
usage() {
  cat <<'USAGE'
AI fleet onboarding for macOS and Linux.
  onboard.sh                  interactive: join fleet, set up Ollama, scan, publish inventory
  onboard.sh --yes            accept all defaults (installs + recommended models)
  onboard.sh --models "qwen2.5-coder:14b phi4:14b"   pull these models
  onboard.sh --allow-root ~/code --allow-root /srv/repos
  onboard.sh --scan-only      just rescan and republish (runs hourly after onboarding)
  onboard.sh --enroll --master https://<master>.<tailnet>.ts.net:8443
                              join with a console code; it asks for the code with input hidden
  onboard.sh --enroll-file PATH --master https://<master>.<tailnet>.ts.net:8443
                              join with the code read from PATH (mode 0600 or 0400, owned by you)
  (--enroll CODE still works but leaves the single-use code in your shell history)
  onboard.sh --remote-models  let the console install/remove Ollama models on this node
USAGE
}
need_arg() { [ -n "${2:-}" ] || { echo "$1 needs a value"; exit 1; }; }
while [ $# -gt 0 ]; do
  case "$1" in
    --scan-only) SCAN_ONLY=1 ;;
    --yes|-y) YES=1 ;;
    --remote-models) REMOTE_MODELS=1 ;;
    --models) need_arg "$@"; MODELS="$2"; shift ;;
    --allow-root) need_arg "$@"; ALLOW_ROOTS+=("$2"); ALLOW_ROOTS_SET=1; shift ;;
    --enroll)  # no value: ask on the terminal. A value still works, but it lands in shell history and argv.
      if [ -n "${2:-}" ] && [[ "$2" != -* ]]; then ENROLL="$2"; ENROLL_MODE=argv; shift; else ENROLL_MODE=prompt; fi ;;
    --enroll-file) need_arg "$@"; ENROLL_FILE="$2"; ENROLL_MODE=file; shift ;;
    --master) need_arg "$@"; MASTER="${2%/}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option $1 (see --help)"; exit 1 ;;
  esac
  shift
done
if [ -n "$ENROLL_MODE" ] && [ -z "$MASTER" ]; then
  echo "--master is required with --enroll (e.g. --master https://<master>.<tailnet>.ts.net:8443)"; exit 1
fi
if [ -n "$MASTER" ] && [[ "$MASTER" != https://* ]]; then
  echo "--master must be the master's https:// address from tailscale serve, e.g. https://<master>.<tailnet>.ts.net:8443"; exit 1
fi
if [ "$ENROLL_MODE" = argv ]; then
  echo "Warning: '--enroll CODE' leaves the single-use code in your shell history and the process list."
  echo "         Next time use '--enroll' with no value (it asks, input hidden) or '--enroll-file PATH'."
fi

# The script file, when run from one (`bash onboard.sh`, or sourced by the tests): bash then sets
# BASH_SOURCE[0] to $0. Under `curl | bash -s` BASH_SOURCE is empty and $0 is just the shell's name.
ONBOARD_SELF=""
[ "${BASH_SOURCE[0]:-}" = "$0" ] && ONBOARD_SELF="$0"

OS="$(uname -s)"
[ "$OS" = Darwin ] || [ "$OS" = Linux ] || { echo "Unsupported OS $OS (use onboard.ps1 on Windows)"; exit 1; }
SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"
say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
# Prompts read the terminal, not stdin: under `curl ... | bash -s` stdin is the script itself.
TTY="${ONBOARD_TTY:-/dev/tty}"
tty_read() {  # tty_read VAR "prompt"; returns 1 when there is no terminal to ask
  local reply=""
  { exec 3<"$TTY"; } 2>/dev/null || return 1
  if ! IFS= read -rp "$2" reply <&3; then exec 3<&-; return 1; fi
  exec 3<&-
  printf -v "$1" '%s' "$reply"
}
tty_read_secret() {  # like tty_read, but the answer is not echoed
  local reply=""
  { exec 3<"$TTY"; } 2>/dev/null || return 1
  if ! IFS= read -rsp "$2" reply <&3; then exec 3<&-; echo; return 1; fi
  exec 3<&-
  echo
  printf -v "$1" '%s' "$reply"
}
ask() {
  [ "$YES" = 1 ] && return 0
  local a=""
  tty_read a "$1 [Y/n] " || { echo "$1 -> no terminal to ask: skipped (re-run with --yes to accept defaults)"; return 1; }
  [[ -z "$a" || "$a" =~ ^[Yy] ]]
}
have() { command -v "$1" >/dev/null 2>&1; }
ensure_fleet_dir() { mkdir -p "$FLEET_DIR/public"; chmod 700 "$FLEET_DIR"; }

# The enrollment code is single use but still a credential for 30 minutes: it never goes in argv (ours or a
# child's) or on screen. Ask for it hidden on the terminal, or read it from a private file.
read_enroll_file() {
  local file="$1" mode
  [ -f "$file" ] || { echo "--enroll-file $file: no such file."; return 1; }
  [ -O "$file" ] || { echo "--enroll-file $file must be owned by $(id -un)."; return 1; }
  mode="$(stat -c %a "$file" 2>/dev/null || stat -f %Lp "$file" 2>/dev/null || true)"
  case "$mode" in
    600|400) ;;
    *[1-7]?|*?[1-7])
      echo "--enroll-file $file is accessible by group or others (mode ${mode}): run 'chmod 600 $file' and retry."
      return 1 ;;
    *)
      echo "--enroll-file $file has mode ${mode:-unknown}; it must be 600 or 400: run 'chmod 600 $file' and retry."
      return 1 ;;
  esac
  ENROLL="$(tr -d '[:space:]' < "$file")"
}
resolve_enroll_code() {
  case "$ENROLL_MODE" in
    prompt)
      tty_read_secret ENROLL "Enrollment code from the console (input hidden): " || {
        echo "--enroll without a code needs a terminal to ask for it; use --enroll-file PATH instead."; exit 1; } ;;
    file) read_enroll_file "$ENROLL_FILE" || exit 1 ;;
  esac
  ENROLL="${ENROLL//[[:space:]]/}"
  if [ -n "$ENROLL_MODE" ] && [ -z "$ENROLL" ]; then echo "No enrollment code given."; exit 1; fi
  return 0
}

# BEGIN launchd plist helper
write_launchd_plist() {
  python3 - "$@" <<'PY'
import plistlib
import sys

path, label, run_at_load, keep_alive, interval, stdout, stderr, env_count, *items = sys.argv[1:]
env_items = items[:int(env_count) * 2]
program_arguments = items[int(env_count) * 2:]
data = {"Label": label, "ProgramArguments": program_arguments}
if env_items:
    data["EnvironmentVariables"] = dict(zip(env_items[::2], env_items[1::2]))
if run_at_load:
    data["RunAtLoad"] = True
if keep_alive:
    data["KeepAlive"] = True
if interval:
    data["StartInterval"] = int(interval)
if stdout:
    data["StandardOutPath"] = stdout
if stderr:
    data["StandardErrorPath"] = stderr
with open(path, "wb") as stream:
    plistlib.dump(data, stream, fmt=plistlib.FMT_XML, sort_keys=False)
PY
}
# END launchd plist helper

# (Re)load a LaunchAgent. `launchctl bootout` returns before the job is gone, so an immediate bootstrap
# can fail with "Bootstrap failed: 5: Input/output error" on a re-run; wait for it and retry instead.
reload_launch_agent() {
  local plist="$1" label domain="gui/$(id -u)" i
  label="$(basename "$plist" .plist)"
  launchctl bootout "$domain" "$plist" 2>/dev/null || true
  for i in 1 2 3 4 5 6 7 8 9 10; do
    launchctl print "$domain/$label" >/dev/null 2>&1 || break
    sleep "${RELOAD_WAIT:-0.5}"
  done
  for i in 1 2 3 4 5; do
    launchctl bootstrap "$domain" "$plist" 2>/dev/null && return 0
    sleep "${RELOAD_WAIT:-1}"
  done
  echo "Could not start $label: run 'launchctl bootstrap $domain $plist' to see why, then re-run."
  return 1
}

systemd_quote() {
  local mode="$1"; shift
  python3 - "$mode" "$@" <<'PY'
import sys

mode, *values = sys.argv[1:]
escapes = {
    "\a": r"\a", "\b": r"\b", "\f": r"\f", "\n": r"\n",
    "\r": r"\r", "\t": r"\t", "\v": r"\v", "\\": r"\\",
    '"': r'\"',
}

def quote(value):
    value = value.replace("%", "%%")
    if mode == "exec":
        value = value.replace("$", "$$")
    escaped = "".join(escapes.get(char, f"\\x{ord(char):02x}" if ord(char) < 32 or ord(char) == 127 else char) for char in value)
    return f'"{escaped}"'

rendered = " ".join(quote(value) for value in values)
sys.stdout.buffer.write(rendered.encode("utf-8") + b"\n")
PY
}

ram_gb() {
  if [ "$OS" = Darwin ]; then echo $(( $(sysctl -n hw.memsize) / 1073741824 ))
  else awk '/MemTotal/ {print int($2/1048576)}' /proc/meminfo; fi
}
gpu_gb() {  # largest NVIDIA GPU memory in GB, 0 if none
  have nvidia-smi && nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null \
    | sort -n | tail -1 | awk '{print int($1/1024)}' || echo 0
}

# ---------- prerequisites ----------
ensure_basics() {
  if [ "$OS" = Darwin ]; then
    have brew || { echo "Install Homebrew first: https://brew.sh"; exit 1; }
    have python3 || brew install python
  else
    local pm=""
    for p in apt-get dnf yum pacman zypper apk; do have "$p" && { pm="$p"; break; }; done
    pkg() {
      case "$pm" in
        apt-get|dnf|yum) $SUDO "$pm" install -y "$@" ;;
        pacman) $SUDO pacman -S --noconfirm "$@" ;;
        zypper) $SUDO zypper --non-interactive install "$@" ;;
        apk) $SUDO apk add "$@" ;;
        *) echo "No supported package manager; install $* yourself and re-run."; exit 1 ;;
      esac
    }
    have curl || pkg curl
    have python3 || pkg python3
    have systemctl || { echo "This script needs systemd on Linux."; exit 1; }
  fi
}

# ---------- Tailscale ----------
TS=""
TAILSCALE_APP="${TAILSCALE_APP:-/Applications/Tailscale.app/Contents/MacOS/Tailscale}"  # tests point it elsewhere
find_tailscale() {
  if [ "$OS" = Darwin ] && [ -x "$TAILSCALE_APP" ]; then
    TS="$TAILSCALE_APP"
  elif have tailscale; then TS="$(command -v tailscale)"; fi
}
install_tailscale() {
  find_tailscale
  if [ -z "$TS" ]; then
    say "Installing Tailscale"
    if [ "$OS" = Darwin ]; then
      brew install --cask tailscale; open -a Tailscale
      echo "Sign in to Tailscale from the menu bar (same account as the master)."
      local _enter=""; tty_read _enter "Press Enter once you are signed in. " || true
    else
      curl -fsSL https://tailscale.com/install.sh | sh
    fi
    find_tailscale
    [ -n "$TS" ] || { echo "Tailscale was installed but its CLI was not found; open the Tailscale app once, then re-run."; exit 1; }
  fi
  if [ "$OS" = Darwin ] && [ -z "$(tailnet_ip)" ]; then
    echo "Waiting for Tailscale to sign in (menu bar icon > Log in)..."
    for _ in $(seq 1 90); do [ -n "$(tailnet_ip)" ] && break; sleep 2; done
  fi
}
tailnet_tags() {
  "$TS" status --json 2>/dev/null | python3 -c 'import sys,json;print(",".join((json.load(sys.stdin).get("Self") or {}).get("Tags") or []))' 2>/dev/null || true
}
tag_tailscale() {
  local tags; tags="$(tailnet_tags)"
  if [[ "$tags" != *tag:llm-node* ]]; then
    say "Joining the tailnet as tag:llm-node (log in if a URL appears)"
    # No --reset: keep the machine's existing Tailscale settings (routes, DNS, exit node).
    local up=("$TS" up --advertise-tags=tag:llm-node); [ "$OS" = Linux ] && up=($SUDO "${up[@]}")
    if ! "${up[@]}"; then
      echo "Could not tag this machine as tag:llm-node. Two usual causes:"
      echo " - the tailnet policy has no tag:llm-node owner: paste tailscale/policy.hujson into the Tailscale"
      echo "   admin console (Access controls) and re-run;"
      echo " - Tailscale wants this machine's existing non-default flags repeated: run the command it suggests"
      echo "   above, keeping --advertise-tags=tag:llm-node, then re-run this script."; exit 1
    fi
  fi
}
ensure_tailscale() { install_tailscale; tag_tailscale; }
tailnet_ip() { [ -n "$TS" ] && "$TS" ip -4 2>/dev/null | head -1 || true; }
# The name the controller sees in `tailscale status` (HostName, lowercased); enrollment binds the token to it.
tailnet_hostname() {
  local name=""
  [ -n "$TS" ] && name="$("$TS" status --json 2>/dev/null | python3 -c 'import sys,json;print((json.load(sys.stdin).get("Self") or {}).get("HostName") or "")' 2>/dev/null || true)"
  [ -n "$name" ] || name="$(hostname -s 2>/dev/null || hostname)"
  printf '%s\n' "${name%%.*}" | tr '[:upper:]' '[:lower:]'
}

# ---------- Ollama ----------
recommended_models() {
  local ram gpu; ram="$(ram_gb)"; gpu="$(gpu_gb)"
  if [ "$gpu" -ge 24 ] || [ "$ram" -ge 48 ]; then echo "qwen3-coder:30b gpt-oss:20b qwen3:8b"
  elif [ "$ram" -ge 32 ]; then echo "qwen3-coder:30b qwen3:14b qwen3:4b"
  # 16-31 GB: the fleet's benchmarked 14B models (~9 GB each); Ollama keeps one loaded at a time here.
  # glm-4.7-flash (19 GB) does not fit.
  elif [ "$ram" -ge 16 ]; then echo "qwen2.5-coder:14b phi4:14b"
  else echo "qwen3:4b"; fi
}

# Runs `ollama serve` from our own LaunchAgent so the tailnet bind survives logout and reboot
# (launchctl setenv, what Ollama's FAQ suggests, is lost on reboot).
run_ollama_mac() {
  local ip="$1" bin la="$HOME/Library/LaunchAgents/local.ai-fleet.ollama.plist"
  local env_vars=(
    OLLAMA_HOST "127.0.0.1:11434"
    OLLAMA_KEEP_ALIVE "10m"
    OLLAMA_FLASH_ATTENTION "1"
    OLLAMA_KV_CACHE_TYPE "q8_0"
  )
  bin="$(command -v ollama || echo /Applications/Ollama.app/Contents/Resources/ollama)"
  brew services stop ollama >/dev/null 2>&1 || true
  osascript -e 'quit app "Ollama"' >/dev/null 2>&1 || true
  if [ "$(ram_gb)" -le 16 ]; then
    env_vars+=(
      OLLAMA_MAX_LOADED_MODELS "1"
      OLLAMA_NUM_PARALLEL "1"
      OLLAMA_CONTEXT_LENGTH "16384"
    )
  fi
  mkdir -p "$HOME/Library/LaunchAgents"
  write_launchd_plist "$la" "local.ai-fleet.ollama" 1 1 "" "" "$FLEET_DIR/ollama.log" \
    "$(( ${#env_vars[@]} / 2 ))" "${env_vars[@]}" "$bin" "serve"
  reload_launch_agent "$la"
  # An if, not `[ ] && echo`: as the last command that would fail the function (and, under set -e, the run)
  # on a Mac without Ollama.app.
  if [ -d /Applications/Ollama.app ]; then
    echo "Ollama.app was quit; remove it from Login Items so it doesn't start a second server."
  fi
}

configure_ollama() {
  local ip="$1"
  if ! have ollama && [ ! -d /Applications/Ollama.app ]; then
    ask "Ollama is not installed. Install it to serve local models?" || return 0
    if [ "$OS" = Darwin ]; then brew install ollama; else curl -fsSL https://ollama.com/install.sh | sh; fi
  fi
  say "Configuring Ollama to listen on loopback only (127.0.0.1:11434); the runner is the only way in"
  if [ "$OS" = Darwin ]; then
    run_ollama_mac "$ip"
  else
    local env_host env_keep_alive env_flash_attention
    env_host="$(systemd_quote environment "OLLAMA_HOST=127.0.0.1:11434")"
    env_keep_alive="$(systemd_quote environment "OLLAMA_KEEP_ALIVE=10m")"
    env_flash_attention="$(systemd_quote environment "OLLAMA_FLASH_ATTENTION=1")"
    $SUDO mkdir -p /etc/systemd/system/ollama.service.d
    $SUDO tee /etc/systemd/system/ollama.service.d/fleet.conf >/dev/null <<EOF
[Unit]
After=tailscaled.service
Wants=tailscaled.service
[Service]
Environment=$env_host
Environment=$env_keep_alive
Environment=$env_flash_attention
Restart=always
RestartSec=5
EOF
    $SUDO systemctl daemon-reload
    $SUDO systemctl enable --now ollama
    $SUDO systemctl restart ollama
  fi
  for _ in $(seq 1 30); do curl -fsS "http://127.0.0.1:11434/api/tags" >/dev/null 2>&1 && break; sleep 1; done

  local have_models want
  have_models="$(curl -fsS "http://127.0.0.1:11434/api/tags" 2>/dev/null | python3 -c 'import sys,json;print(len(json.load(sys.stdin)["models"]))' 2>/dev/null || echo 0)"
  want="$MODELS"
  if [ -z "$want" ] && [ "$have_models" = 0 ]; then
    want="$(recommended_models)"
    ask "No models yet. Pull recommended models for $(ram_gb)GB RAM ($want)?" || want=""
  fi
  local ollama_cli; ollama_cli="$(command -v ollama || echo /Applications/Ollama.app/Contents/Resources/ollama)"
  for m in $want; do OLLAMA_HOST="127.0.0.1:11434" "$ollama_cli" pull "$m"; done
}

# ---------- inventory scan ----------
scan() {
  FLEET_DIR="$FLEET_DIR" TS_IP="$1" python3 - <<'PY'
import glob, json, os, platform, shutil, socket, subprocess, time, urllib.request
from pathlib import Path

home = Path.home()
ip = os.environ.get("TS_IP", "")
mac = platform.system() == "Darwin"

def run(cmd, timeout=5):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (out.stdout or out.stderr).strip()
    except Exception:
        return ""

def get_json(url, timeout=2):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.load(r)
    except Exception:
        return None

def hardware():
    hw = {"os": platform.system(), "os_version": platform.release(), "arch": platform.machine(),
          "hostname": socket.gethostname().split(".")[0].lower()}
    if mac:
        hw["cpu"] = run(["sysctl", "-n", "machdep.cpu.brand_string"])
        hw["ram_gb"] = int(run(["sysctl", "-n", "hw.memsize"]) or 0) // 2**30
        hw["gpu"] = "Apple Silicon (unified memory)" if platform.machine() == "arm64" else ""
    else:
        hw["cpu"] = next((l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name")), "")
        hw["ram_gb"] = int(next(l.split()[1] for l in open("/proc/meminfo") if l.startswith("MemTotal"))) // 2**20
        gpus = run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"]) if shutil.which("nvidia-smi") else ""
        hw["gpu"] = gpus.replace("\n", "; ")
    return hw

# Model servers: port -> (engine, path). Probed on loopback and on the tailnet IP.
# ROUTED ports match the controller probes, Tailscale policy and Windows firewall; others are inventory-only.
ROUTED = {11434, 8000, 1234, 8080}
SERVERS = {11434: ("ollama", "/api/tags"), 1234: ("lmstudio", "/v1/models"), 8000: ("vllm/openai", "/v1/models"),
           8080: ("llama.cpp/openai", "/v1/models"), 1337: ("jan", "/v1/models"), 4891: ("gpt4all", "/v1/models"),
           5000: ("openai-compatible", "/v1/models")}

def servers():
    found = []
    for port, (engine, path) in SERVERS.items():
        for host in ([ip] if ip else []) + ["127.0.0.1"]:
            body = get_json(f"http://{host}:{port}{path}")
            if body is None:
                continue
            if engine == "ollama":
                models = [{"name": m.get("name"), "size_gb": round(m.get("size", 0) / 1e9, 1),
                           "params": (m.get("details") or {}).get("parameter_size"),
                           "quant": (m.get("details") or {}).get("quantization_level")} for m in body.get("models", [])]
            else:
                models = [{"name": m.get("id")} for m in body.get("data", [])]
            found.append({"engine": engine, "port": port, "models": models,
                          "reachable_from_master": bool(ip) and host == ip and port in ROUTED,
                          "hint": ("" if host == ip and port in ROUTED
                                   else f"port {port} isn't routed by the fleet; serve it on 8000, 1234 or 8080" if host == ip
                                   else f"bound to localhost only; bind it to {ip or 'the tailnet IP'} to use it in the fleet")})
            break
    return found

def installed_engines():
    checks = {
        "ollama": shutil.which("ollama") or ("/Applications/Ollama.app" if Path("/Applications/Ollama.app").exists() else None),
        "lmstudio": shutil.which("lms") or next((p for p in ["/Applications/LM Studio.app", str(home / ".lmstudio")] if Path(p).exists()), None),
        "llama.cpp": shutil.which("llama-server") or shutil.which("llama-cli"),
        "vllm": shutil.which("vllm"),
        "mlx-lm": shutil.which("mlx_lm.server") or shutil.which("mlx_lm.generate"),
        "jan": next((p for p in ["/Applications/Jan.app", str(home / "jan")] if Path(p).exists()), None),
        "gpt4all": next(iter(glob.glob("/Applications/GPT4All*")), None),
        "localai": shutil.which("local-ai"),
        "docker": shutil.which("docker"),
    }
    return {k: v for k, v in checks.items() if v}

def model_files():
    files = []
    hf = home / ".cache/huggingface/hub"
    for d in sorted(hf.glob("models--*"))[:200]:
        files.append({"source": "huggingface", "name": d.name[8:].replace("--", "/")})
    lms = home / ".lmstudio/models"
    for f in sorted(lms.glob("*/*/*.gguf"))[:200] if lms.exists() else []:
        files.append({"source": "lmstudio", "name": f"{f.parent.parent.name}/{f.parent.name}/{f.name}", "size_gb": round(f.stat().st_size / 1e9, 1)})
    seen = set()
    for base in [home / "models", home / "Models", home / "Downloads", home / "llama.cpp/models"]:
        for f in list(base.glob("**/*.gguf"))[:100] if base.exists() else []:
            if f.name not in seen:
                seen.add(f.name)
                files.append({"source": "gguf", "name": f.name, "path": str(f), "size_gb": round(f.stat().st_size / 1e9, 1)})
    return files

def docker_llm_containers():
    if not shutil.which("docker"):
        return []
    out = run(["docker", "ps", "--format", "{{.Image}}\t{{.Ports}}\t{{.Names}}"])
    keys = ("ollama", "vllm", "llama", "localai", "text-generation", "tgi", "lmdeploy", "sglang", "litellm", "kimi")
    return [dict(zip(["image", "ports", "name"], l.split("\t"))) for l in out.splitlines() if any(k in l.lower() for k in keys)]

AGENT_CLIS = {"claude": "Claude Code", "codex": "OpenAI Codex", "gemini": "Gemini CLI", "qwen": "Qwen Code",
              "kimi": "Kimi CLI", "aider": "Aider", "opencode": "OpenCode", "goose": "Goose", "crush": "Crush",
              "cursor-agent": "Cursor Agent", "amp": "Amp", "copilot": "GitHub Copilot CLI", "llm": "llm (Simon Willison)"}
DESKTOP_APPS = ["Claude", "Codex", "ChatGPT", "Cursor", "Windsurf", "Zed", "LM Studio", "Ollama", "Jan", "Msty", "AnythingLLM"]

# Per-user install dirs are often missing from PATH in scripts and launchd/systemd jobs.
USER_BIN_DIRS = [home / ".local/bin", home / ".claude/local", home / ".npm-global/bin", home / ".bun/bin",
                 home / ".cargo/bin", home / ".volta/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
SEARCH_PATH = os.pathsep.join([os.environ.get("PATH", "")] + [str(d) for d in USER_BIN_DIRS]
                              + glob.glob(str(home / ".nvm/versions/node/*/bin")))
BUNDLED = {"codex": ["/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
                     "/Applications/Codex.app/Contents/Resources/codex"]}

def agents():
    found = []
    for cmd, label in AGENT_CLIS.items():
        path = shutil.which(cmd, path=SEARCH_PATH)
        if not path:
            path = next((c for c in BUNDLED.get(cmd, []) if Path(c).exists()), None)
        if path:
            version = run([path, "--version"]).splitlines()[:1]
            found.append({"cli": cmd, "name": label, "path": path, "version": version[0] if version else ""})
    return found

def apps():
    if mac:
        return [a for a in DESKTOP_APPS if Path(f"/Applications/{a}.app").exists() or (home / f"Applications/{a}.app").exists()]
    return [a for a in DESKTOP_APPS if shutil.which(a.lower().replace(" ", "-"))]

srv = servers()
manifest = {
    "schema": 1, "scanned_at": int(time.time()), "tailnet_ip": ip,
    "hardware": hardware(), "servers": srv, "engines": installed_engines(),
    "model_files": model_files(), "docker": docker_llm_containers(),
    "agents": agents(), "apps": apps(),
}
fleet_dir = Path(os.environ["FLEET_DIR"])
(fleet_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
# Published copy: no file paths (they leak usernames/layout).
public = json.loads(json.dumps(manifest))
for f in public["model_files"]:
    f.pop("path", None)
for a in public["agents"]:
    a.pop("path", None)
public["engines"] = sorted(public["engines"])
(fleet_dir / "public" / "fleet.json").write_text(json.dumps(public, indent=2))

hw = manifest["hardware"]
print(f"\n{hw['hostname']}: {hw['os']} {hw['arch']}, {hw['ram_gb']}GB RAM, {hw.get('gpu') or 'no GPU detected'}")
print(f"Tailnet IP: {ip or 'not connected'}")
print("\nModel servers:")
for s in srv:
    flag = "fleet-ready" if s["reachable_from_master"] else "LOCAL ONLY"
    print(f"  {s['engine']:<18} :{s['port']:<6} {len(s['models'])} models  [{flag}]")
    for m in s["models"][:12]:
        print(f"      - {m['name']}")
    if s["hint"]:
        print(f"      hint: {s['hint']}")
if not srv:
    print("  none running")
print("\nInstalled engines: " + (", ".join(manifest["engines"]) or "none"))
print(f"Model files on disk: {len(manifest['model_files'])}")
for f in manifest["model_files"][:10]:
    print(f"  - [{f['source']}] {f['name']}")
if manifest["docker"]:
    print("LLM containers: " + ", ".join(c["image"] for c in manifest["docker"]))
print("Agent CLIs: " + (", ".join(f"{a['name']} {a['version']}".strip() for a in manifest["agents"]) or "none"))
print("Desktop AI apps: " + (", ".join(manifest["apps"]) or "none"))
print(f"\nInventory: {fleet_dir / 'manifest.json'}")
PY
}

# ---------- publish inventory + hourly rescan ----------
# Keep a copy of this script in $FLEET_DIR for the hourly rescan and later re-runs. Under `curl | bash -s`
# there is no file to copy ($0 is "bash", and a file of that name in the cwd is not this script), so fetch it
# from the master; call this before tagging, while this machine can still reach the master's https port.
# Either way the copy must parse (bash -n) before it replaces the saved one.
save_self_copy() {
  local self="$FLEET_DIR/onboard.sh"
  [ "${SELF_SAVED:-0}" = 1 ] && return 0
  SELF_SAVED=1
  if [ -n "$ONBOARD_SELF" ] && [ -f "$ONBOARD_SELF" ] && [ -r "$ONBOARD_SELF" ]; then
    if [ "$(cd "$(dirname "$ONBOARD_SELF")" && pwd)/$(basename "$ONBOARD_SELF")" != "$self" ]; then
      if cp "$ONBOARD_SELF" "$self.tmp" && bash -n "$self.tmp"; then
        mv "$self.tmp" "$self"
      else
        rm -f "$self.tmp"
        echo "Could not save a copy of onboard.sh in $FLEET_DIR (copy failed or does not parse)."
      fi
    fi
  elif [ -n "$MASTER" ] && curl -fsS --max-time 30 "$MASTER/enroll/onboard.sh" -o "$self.tmp" \
      && bash -n "$self.tmp"; then
    mv "$self.tmp" "$self"
  else
    rm -f "$self.tmp"
    [ -f "$self" ] || echo "Could not save a copy of onboard.sh in $FLEET_DIR; the hourly rescan needs it. Copy the file there and re-run."
  fi
  [ -f "$self" ] && chmod 700 "$self"
  return 0
}

install_services() {
  local ip="$1" self="$FLEET_DIR/onboard.sh" py
  py="$(command -v python3)"
  save_self_copy
  # The :11435 inventory server is retired (docs/SPEC-networking.md 5.1): the runner reports inventory in /health.
  say "Rescanning hourly (inventory goes to the controller through the runner; port $INFO_PORT is retired)"
  if [ "$OS" = Darwin ]; then
    local la="$HOME/Library/LaunchAgents"; mkdir -p "$la"
    if [ -f "$la/local.ai-fleet.info.plist" ]; then
      launchctl bootout "gui/$(id -u)" "$la/local.ai-fleet.info.plist" 2>/dev/null || true
      rm -f "$la/local.ai-fleet.info.plist"
    fi
    write_launchd_plist "$la/local.ai-fleet.scan.plist" "local.ai-fleet.scan" "" "" 3600 \
      "$FLEET_DIR/scan.log" "$FLEET_DIR/scan.log" 2 \
      PATH "$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin" \
      FLEET_DIR "$FLEET_DIR" \
      "/bin/bash" "$self" "--scan-only"
    reload_launch_agent "$la/local.ai-fleet.scan.plist"
  else
    local user scan_exec scan_fleet_env
    user="$(id -un)"
    scan_exec="$(systemd_quote exec "/bin/bash" "$self" "--scan-only")"
    scan_fleet_env="$(systemd_quote environment "FLEET_DIR=$FLEET_DIR")"
    if [ -f /etc/systemd/system/ai-fleet-info.service ]; then
      $SUDO systemctl disable --now ai-fleet-info.service || true
      $SUDO rm -f /etc/systemd/system/ai-fleet-info.service
    fi
    $SUDO tee /etc/systemd/system/ai-fleet-scan.service >/dev/null <<EOF
[Unit]
Description=AI fleet node rescan
[Service]
Type=oneshot
User=$user
Environment=$scan_fleet_env
ExecStart=$scan_exec
EOF
    $SUDO tee /etc/systemd/system/ai-fleet-scan.timer >/dev/null <<EOF
[Unit]
Description=Hourly AI fleet node rescan
[Timer]
OnBootSec=2min
OnUnitActiveSec=1h
[Install]
WantedBy=timers.target
EOF
    $SUDO systemctl daemon-reload
    $SUDO systemctl enable --now ai-fleet-scan.timer
  fi
}

# ---------- agent runner ----------
# The runner lets the master start Claude Code / Codex / Ollama jobs here (tailnet only, port 11436).
# Its source is embedded below by nodes/build.py from nodes/runner.py; edit runner.py, then rebuild.
write_runner() {
  # Drop build.py's marker lines so the installed file is byte-identical to the master's nodes/runner.py:
  # the controller compares their digests to show "update available".
  python3 -c '
import sys
lines = sys.stdin.read().splitlines(keepends=True)
if lines and lines[0].startswith("# >>> runner.py"):
    lines = lines[1:]
if lines and lines[-1].rstrip("\n") == "# <<< runner.py":
    lines = lines[:-1]
sys.stdout.write("".join(lines))' > "$FLEET_DIR/runner.py" <<'RUNNER_PY'
# >>> runner.py (generated by nodes/build.py; do not edit here)
#!/usr/bin/env python3
"""Small, dependency-free HTTP runner for detached agent jobs.

CLI note: the installed Codex CLI (checked 2026-11-10) accepts ``-s`` on
``codex exec`` but not on ``codex exec resume``.  Resumes therefore use the
equivalent ``-c sandbox_mode=...`` setting.  Claude was not installed on the
development machine; its print/stream-json flags follow the runner spec.

Prompts go to agents on stdin (a 0600 file), never argv: argv is visible to every local user
via ps, and Claude's variadic --allowedTools would otherwise swallow a trailing prompt.
"""

import datetime
import fnmatch
import glob
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


VERSION = "2"
RUNNER_DIGEST = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
MODES = ("read-only", "supervised", "auto-edit", "full")
MODE_RANK = {name: rank for rank, name in enumerate(MODES)}
JOB_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
GATE_PROFILE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
GATE_ARG = re.compile(r"^[A-Za-z0-9_./:=@+,-]{1,200}$")
MODEL_REF = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}(/[a-z0-9][a-z0-9._-]{0,63})?(:[A-Za-z0-9][A-Za-z0-9._-]{0,63})?$")
DERIVED_MODEL = re.compile(r"^fleet-[a-z0-9][a-z0-9.-]{0,60}$")
KEEP_ALIVE = re.compile(r"^(?:[0-9]+(?:ms|s|m|h))+$")
KEEP_ALIVE_DIGITS = 9
TOOL_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\(.{0,200}\))?$")
FINAL_OPERATION_STATES = {"ready", "removed", "failed", "blocked", "cancelled"}
JOB_REQUEST_KEYS = {
    "id", "agent", "engine", "prompt", "mode", "repo", "worktree", "cwd", "model", "gate", "gate_args",
    "allowed_tools", "resume_session", "instructions", "policy", "policy_hash",
    "effort", "tools", "max_turns", "max_cost_usd",
    # docs/SPEC-opencode-map.md M7: the repo-relative paths a map task may read
    "paths",
    # account pools and limit handoff (docs/SPEC-limit-handoff.md 3.1, 4.3)
    "profile", "base_branch", "source_job",
    # Part H: the task kind picks the lean worker profile and the turn/context caps
    "kind",
    # Part H 3.3: a capped job's id; the new job carries on in its worktree and branch
    "continue_job",
}
PROFILE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
PROFILE_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
HANDOFF_BRANCH = re.compile(r"^fleet/t-[0-9a-f]{8}$")
# Never committed by a checkpoint (matched against each path's file name).
CHECKPOINT_SECRET_GLOBS = (".env*", "*.pem", "*.key", "*.p12", "*.pfx", "*.keystore", ".npmrc", ".netrc",
                           "id_*", "*credentials*", "*secret*")
EFFORTS = ("low", "medium", "high")
BUILTIN_DENIED = (
    ".ssh", ".aws", ".gnupg", ".config/gcloud", ".kube", ".docker", "Library/Keychains",
)
PUBLIC_JOB_KEYS = (
    "id", "agent", "engine", "mode", "state", "exit_code", "session_id", "cwd",
    "worktree", "branch", "started_at", "ended_at", "result", "denials",
    "gate", "runs", "instructions", "policy_hash", "usage", "num_turns", "limits_applied", "error",
    "profile", "account_label", "group_gone", "kind", "cap", "last_context", "denied_commands",
)

DMR_DEFAULT_URL = "http://127.0.0.1:12434/engines/v1"

# Part H batch 2 (docs/SPEC-token-budget.md 3.1, 3.2): lean worker profile and per-kind caps.
WORKER_DIR = Path(__file__).resolve().parent / "worker"
LEAN_PROFILE_KIND = {"build": "build", "fix": "fix", "review": "review", "re_review": "review",
                     "final_review": "review", "security_review": "review", "audit": "review", "test": "test"}
# Kinds that only read and report (budget.REVIEW_KINDS). An audit reads an area, not a diff.
REVIEW_KINDS = frozenset({"review", "re_review", "final_review", "security_review", "audit"})
# The only tools a review or audit may run with, whatever the stored rules or the job body say (the controller's
# budget.REVIEW_READ_TOOLS is the same list). A name may carry an argument, e.g. Grep(src/**).
REVIEW_READ_TOOLS = ("Read", "Grep", "Glob")
# Kinds this runner knows beyond the build caps; reported in /health so the controller can refuse `audit` on a
# runner that predates it (an old runner would run it with the build caps).
SUPPORTED_KINDS = ("audit",)
# Same shape and defaults as master/controller/tokens.py DEFAULT_CAPS; FLEET_TOKEN_CAPS overrides per kind.
DEFAULT_TOKEN_CAPS = {
    "build": {"turns": 120, "context": 150_000},
    "fix": {"turns": 120, "context": 150_000},
    "review": {"turns": 30, "context": 100_000},
    "re_review": {"turns": 15},
    "test": {"turns": 20},
    # A whole-branch final review and a security review read far more than a round review. Without their own
    # keys they fell into the `review` bucket (30 turns / 100k) and capped before reaching a verdict; the paid
    # review then had to be run a second time. See docs/TOKEN-AUDIT-2026-11-16.md 2.3.
    "final_review": {"turns": 60, "context": 250_000},
    "security_review": {"turns": 60, "context": 250_000},
    # docs/SPEC-review-caps-2026-12-05.md R1: a read-only audit of an area; 150k because the cap fires after the turn
    # ends and the stop run resumes the whole session.
    "audit": {"turns": 60, "context": 150_000},
}
CONTEXT_RESUME_SHARE = 0.8  # message() refuses a session already holding this share of its kind's context cap
LEAD_KINDS = ("lead", "orchestrator")
STOP_INSTRUCTION = "stop, commit, write a <=300-word handoff summary"
# A review that hits a cap writes its report, not a handoff (docs/SPEC-review-caps-2026-12-05.md R3).
REVIEW_STOP_INSTRUCTION = (
    "Stop reading. Write your report now from what you have. Start with the verdict line, then the HIGH/MED/LOW "
    "findings, then anything else the brief asked for. Mark every part you did not reach NOT REVIEWED and every "
    "claim you did not check UNVERIFIED. Keep it under 15,000 characters. Do not commit.")
CONTEXT_CAPPED_TEXT = ("context_capped: this session is at its context cap; start a fresh task seeded with its "
                       "report or handoff")
_REFUSED_RE = re.compile(r"permission|denied|not allowed|requires approval|refus|haven't granted", re.I)
_CLAUDE_POLICY_DENIAL_RE = re.compile(
    r"^(?:Permission to use .+ has been (?:auto-)?denied\.?|"
    r"Permission for this action was denied by Claude Code .+\.?|"
    r"Claude requested permissions to .+, but you haven't granted it yet\.?|"
    r"The user doesn't want to (?:proceed with this tool use|take this action right now)\.|"
    r"Tool permission request failed:)", re.I)


class LoopDetector:
    """Part G 5: a session that hits the same refused tool twice, or repeats the same step (same call or text, same
    result) `turns` times in a row (default 3, FLEET_LOOP_TURNS), is looping. Fed from the job's stream-json events;
    `found` becomes a cap dict `{"reason": "loop", ...}` once, and stays."""

    def __init__(self, turns=None):
        try:
            self.turns = int(turns or os.environ.get("FLEET_LOOP_TURNS") or 3)
        except ValueError:
            self.turns = 3
        self.turns = max(2, self.turns)
        self.calls, self.refused, self.steps, self.found, self.cur = {}, {}, [], None, None

    def _hit(self, kind, detail):
        if self.found is None:
            self.found = {"reason": "loop", "kind": kind, "detail": detail[:200]}

    def _step(self, sig):
        self.steps.append(sig)
        del self.steps[:-self.turns]
        if len(self.steps) == self.turns and len(set(self.steps)) == 1:
            self._hit("no_progress", "%d identical steps in a row" % self.turns)

    def _close(self):
        """One whole turn (its text, each call and each call's result) is one step."""
        cur, self.cur = self.cur, None
        if cur:
            self._step((tuple(cur["texts"]), tuple((self.calls[i][1], cur["results"].get(i)) for i in cur["calls"])))

    def assistant(self, message):
        mid = message.get("id")
        if self.cur is None or mid is None or self.cur["mid"] != mid:
            self._close()
            self.cur = {"mid": mid, "texts": [], "calls": [], "results": {}}
        content = message.get("content") if isinstance(message.get("content"), list) else []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                key = json.dumps([block.get("name"), block.get("input")], sort_keys=True, default=str)
                self.calls[block["id"]] = (block.get("name") or "tool", key)
                self.cur["calls"].append(block["id"])
            elif block.get("type") == "text" and isinstance(block.get("text"), str) and block["text"].strip():
                self.cur["texts"].append(block["text"].strip())

    def tool_result(self, block):
        name, key = self.calls.get(block.get("tool_use_id"), (None, None))
        if name is None:
            return
        body = block.get("content")
        text = body if isinstance(body, str) else json.dumps(body, default=str)
        if block.get("is_error") and _REFUSED_RE.search(text or ""):
            self.refused[key] = self.refused.get(key, 0) + 1
            if self.refused[key] >= 2:
                self._hit("refused_tool", "%s refused twice" % name)
        cur = self.cur
        if cur and block.get("tool_use_id") in cur["calls"]:
            cur["results"][block["tool_use_id"]] = text
            if all(i in cur["results"] for i in cur["calls"]):
                self._close()


CAP_STOP_SECONDS = 300  # the one resumed run that commits and writes the handoff
CAP_STOP_SECONDS_REVIEW = 600  # a review's stop run re-reads the whole context uncached, then writes the report


def lean_enabled():
    return os.environ.get("FLEET_LEAN_PROFILE", "1").strip().lower() not in ("0", "off", "false", "no")


def lean_profile_kind(kind):
    """The worker profile for a task kind; None when the task has no kind (a direct job keeps the old launch)."""
    if not isinstance(kind, str) or not kind:
        return None
    return LEAN_PROFILE_KIND.get(kind, "build")


def lean_module():
    """nodes/worker/profile.py, or None when the worker files are not beside this runner."""
    path = WORKER_DIR / "profile.py"
    if not path.is_file():
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("fleet_worker_profile", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def token_caps(kind):
    """{turns, context} caps for a task kind (any key may be missing); {} for no caps. Caps apply to every Claude
    job that has a kind, whether or not FLEET_LEAN_PROFILE is on (the flag only changes the launch)."""
    if not isinstance(kind, str) or not kind:
        return {}
    caps = {name: dict(values) for name, values in DEFAULT_TOKEN_CAPS.items()}
    try:
        supplied = json.loads(os.environ.get("FLEET_TOKEN_CAPS") or "null")
    except ValueError:
        supplied = None
    if isinstance(supplied, dict):
        for name, values in supplied.items():
            if isinstance(name, str) and isinstance(values, dict):
                caps[name] = {k: v for k, v in values.items()
                              if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0}
    if kind in caps:
        return caps[kind]
    return caps.get(LEAN_PROFILE_KIND.get(kind, "build"), {})


def loopback_base_url(value):
    """Return a normalized local HTTP base URL, refusing any address an external caller could reach."""
    if not isinstance(value, str):
        raise ValueError("engine base_url must be a loopback URL")
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("engine base_url must use loopback (127.0.0.1, localhost or ::1)")
    if parsed.username or parsed.password or not parsed.port:
        raise ValueError("engine base_url must be a loopback URL with an explicit port")
    return value.rstrip("/")


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.URLError(f"redirect refused ({code}); engine requests must stay on loopback")


# No proxies (HTTP(S)_PROXY must not carry a prompt off-host) and no redirects.
_LOOPBACK_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _RefuseRedirect)


def loopback_urlopen(request, timeout=None):
    return _LOOPBACK_OPENER.open(request, timeout=timeout)


def parse_docker_model_ls(output):
    """Parse Docker's JSON-lines model list; malformed rows are contained and unknown fields stay null."""
    models = []
    for line in (output or "").splitlines():
        if line.strip() and not line.lstrip().startswith("{"):
            # Real `docker model ls` prints a table: "MODEL NAME  PARAMETERS ... MODEL ID  CREATED  SIZE".
            fields = line.split()
            if len(fields) < 3 or fields[0] == "MODEL" or not re.match(r"^[\w.\-]+(/[\w.\-]+)*(:[\w.\-]+)?$", fields[0]):
                continue
            digest = next((f for f in fields[1:] if re.fullmatch(r"[0-9a-f]{12}", f)), None)
            models.append({"engine": "dmr", "reference": fields[0], "digest": digest,
                           "size": None, "warm": "unknown", "warm_source": None})
            continue
        try:
            row = json.loads(line)
        except (TypeError, ValueError):
            continue
        if not isinstance(row, dict):
            continue
        reference = row.get("Model") or row.get("model") or row.get("Name") or row.get("name")
        if not isinstance(reference, str) or not reference:
            continue
        digest = row.get("ID") or row.get("Digest") or row.get("digest")
        models.append({"engine": "dmr", "reference": reference,
                       "digest": digest if isinstance(digest, str) else None,
                       "size": None, "warm": "unknown", "warm_source": None})
    return models


class OpenAIEngine:
    """Small dependency-free adapter for DMR's OpenAI-compatible local HTTP API."""
    def __init__(self, base_url, timeout=2, docker_run=None):
        self.base_url = loopback_base_url(base_url)
        self.timeout = timeout
        self.docker_run = docker_run or run_capped
        self._catalog = {"engine": "dmr", "reachable": None, "models": [], "error": None, "checked_at": None}
        self.lock = threading.Lock()
        self.refreshed_at = None

    def request(self, method, path, body=None, timeout=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(self.base_url + path, data=data,
                                         headers={"Content-Type": "application/json"}, method=method)
        with loopback_urlopen(request, timeout=timeout or self.timeout) as response:
            return json.load(response)

    def refresh(self):
        try:
            body = self.request("GET", "/models")
            rows = body.get("data") if isinstance(body, dict) else None
            if not isinstance(rows, list):
                raise ValueError("models response has no data list")
            models = []
            for row in rows:
                reference = row.get("id") if isinstance(row, dict) else None
                if isinstance(reference, str) and reference:
                    models.append({"engine": "dmr", "reference": reference, "digest": None,
                                   "size": None, "warm": "unknown", "warm_source": None})
            try:  # the CLI is optional: its failure must not discard a good /models catalog
                cli_models = parse_docker_model_ls(self.docker_run(["docker", "model", "ls"], timeout=3))
            except Exception:
                cli_models = []
            known = {item["reference"] for item in models}
            models.extend(item for item in cli_models if item["reference"] not in known)
            value = {"engine": "dmr", "reachable": True, "models": models,
                     "error": None, "checked_at": now()}
        except Exception as exc:
            value = {"engine": "dmr", "reachable": False, "models": [],
                     "error": trim(str(exc), 300), "checked_at": now()}
        with self.lock:
            self._catalog = value
            self.refreshed_at = time.monotonic()
        return value

    def age(self):
        """Seconds since the last refresh, or None if it never ran."""
        return None if self.refreshed_at is None else time.monotonic() - self.refreshed_at

    def snapshot(self):
        with self.lock:
            return json.loads(json.dumps(self._catalog))


class EngineCollector:
    def __init__(self, manager, interval=10):
        self.manager, self.interval = manager, interval

    def run_forever(self):
        while True:
            for adapter in self.manager.engine_adapters.values():
                adapter.refresh()
            time.sleep(self.interval)

    def start(self):
        threading.Thread(target=self.run_forever, name="engine-metrics", daemon=True).start()
        return self


def validate_job_policy(value):
    if not isinstance(value, dict):
        raise HttpError(400, "policy must be an object")
    allowed = {"filesystem", "tools", "network", "limits"}
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise HttpError(400, "unknown policy field: " + unknown[0])
    nested = {"filesystem": {"allowed_roots", "denied"},
              "tools": {"claude_allow", "claude_deny"}, "network": {"agents"},
              "limits": {"task_minutes"}}
    for section, keys in nested.items():
        if section not in value:
            continue
        body = value[section]
        if not isinstance(body, dict):
            raise HttpError(400, section + " policy must be an object")
        extra = sorted(set(body) - keys)
        if extra:
            raise HttpError(400, "unknown %s policy field: %s" % (section, extra[0]))
    for field in ("allowed_roots", "denied"):
        paths = value.get("filesystem", {}).get(field)
        if paths is not None and (not isinstance(paths, list) or any(
                not isinstance(path, str) or not (path.startswith("~/") or os.path.isabs(path)) for path in paths)):
            raise HttpError(400, "filesystem.%s must be an absolute path list" % field)
    for field in ("claude_allow", "claude_deny"):
        tools = value.get("tools", {}).get(field)
        if tools is not None and (not isinstance(tools, list) or any(
                not isinstance(tool, str) or not TOOL_NAME.fullmatch(tool) for tool in tools)):
            raise HttpError(400, "tools.%s is invalid" % field)
    network = value.get("network", {}).get("agents")
    if network is not None and network not in ("allow", "deny"):
        raise HttpError(400, "network.agents must be allow or deny")
    minutes = value.get("limits", {}).get("task_minutes")
    if minutes is not None and (not isinstance(minutes, (int, float)) or isinstance(minutes, bool)
                                or not math.isfinite(minutes) or minutes <= 0):
        raise HttpError(400, "limits.task_minutes must be a positive number")
    return value


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def atomic_json(path, value, mode=None):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, sort_keys=True)
        handle.write("\n")
    if mode is not None:
        os.chmod(tmp, mode)
    os.replace(tmp, path)


def read_json(path, default=None):
    try:
        # Node owners commonly edit runner.json with Windows tools, which may add a BOM.
        with open(path, encoding="utf-8-sig") as handle:
            return json.load(handle)
    except OSError:
        return default
    except (ValueError, UnicodeError) as exc:
        # A bad state/config file must be visible in the service log; silently choosing a
        # default can otherwise widen a node's effective policy without an operator noticing.
        print("could not parse JSON %s: %s" % (path, exc), file=sys.stderr)
        return default


def valid_keep_alive(value):
    """Ollama duration syntax, or a bounded JSON integer number of seconds."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value >= -1 and len(str(abs(value))) <= KEEP_ALIVE_DIGITS
    if not isinstance(value, str) or value == "-1" or not KEEP_ALIVE.fullmatch(value):
        return value == "-1"
    return all(len(digits) <= KEEP_ALIVE_DIGITS for digits in re.findall(r"[0-9]+", value))


ERROR_LINE = re.compile(r"^\s*error\b\s*[:\-]", re.IGNORECASE)
SECRET_PATTERNS = (
    re.compile(r"\b(?:sk|pk|rk|ghp|gho|ghs|xox[a-z])[-_][A-Za-z0-9_-]{12,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"(?i)\b(api[_-]?key|token|secret|password|passwd|authorization)(\s*[=:]\s*)\S+"),
    re.compile(r"\b[A-Za-z0-9+/_-]{40,}={0,2}"),
)


def error_line(value, limit=500):
    """One agent error message, redacted of anything key-like and trimmed to its first `limit` characters."""
    text = " ".join(str(value or "").split())
    for pattern in SECRET_PATTERNS:
        text = pattern.sub(lambda m: (m.group(1) + m.group(2) + "[redacted]") if m.lastindex == 2 else "[redacted]", text)
    return text[:limit]


def redact_text(text):
    """`text` with anything key-like replaced by [redacted]; whitespace and line breaks are kept (unlike error_line)."""
    for pattern in SECRET_PATTERNS:
        text = pattern.sub(lambda m: (m.group(1) + m.group(2) + "[redacted]") if m.lastindex == 2 else "[redacted]", text)
    return text


def trim(value, limit=20000):
    value = value if isinstance(value, str) else str(value or "")
    return value[-limit:]


GATE_TIMEOUT_DEFAULT, GATE_TIMEOUT_MIN, GATE_TIMEOUT_MAX = 1800, 300, 7200


def gate_timeout_seconds(env=None):
    """Gate timeout from FLEET_GATE_TIMEOUT: default 1800 s, clamped to 300..7200; a bad value gives the default."""
    raw = (os.environ if env is None else env).get("FLEET_GATE_TIMEOUT")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return GATE_TIMEOUT_DEFAULT
    if not math.isfinite(value):
        return GATE_TIMEOUT_DEFAULT
    return int(min(GATE_TIMEOUT_MAX, max(GATE_TIMEOUT_MIN, value)))


def decode_output(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value or ""


def process_alive(pid):
    if not pid:
        return False
    try:
        if os.name == "nt":
            result = subprocess.run(
                ["tasklist", "/FI", "PID eq %d" % pid, "/NH"],
                capture_output=True, text=True, timeout=3,
            )
            return str(pid) in result.stdout
        os.kill(pid, 0)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def group_alive(pgid):
    """Whether any process is still in the process group `pgid` (the whole group, not just its leader).
    POSIX: killpg(pgid, 0). ProcessLookupError means the group is gone; a permission error means it exists.
    Windows has no process groups to probe, so it falls back to the single process."""
    if not isinstance(pgid, int) or pgid <= 1:
        return False
    if os.name == "nt":
        return process_alive(pgid)
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True  # unknown: never claim a group is gone on a doubtful answer
    return True


def proc_start(pid):
    """Start time of process `pid` as `ps` prints it (the identity that tells a pid from a reused one).
    "" if no such process, None if it could not be determined or the platform has no `ps`."""
    if not isinstance(pid, int) or pid <= 1:
        return None
    if os.name == "nt":
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
               "(Get-Process -Id %d -ErrorAction Stop).StartTime.ToUniversalTime().ToString('o')" % pid]
    else:
        cmd = ["ps", "-o", "lstart=", "-p", str(pid)]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10 if os.name == "nt" else 3,
                             env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        # Error text is never a start time. A missing pid exits non-zero, but so does a broken ps/powershell:
        # call it gone only when a second probe agrees, else unknown.
        return "" if _pid_absent(pid) else None
    return " ".join((out.stdout or "").split())


def _pid_absent(pid):
    if os.name == "nt":
        return not process_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def boot_time():
    """Seconds since the epoch when this machine booted, or None if unknown."""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=3).stdout
            return float(re.search(r"sec = (\d+)", out).group(1))
        if os.name == "nt":
            import ctypes
            ticks = ctypes.windll.kernel32.GetTickCount64
            ticks.restype = ctypes.c_ulonglong  # default int return type would truncate after ~49 days
            return time.time() - ticks() / 1000.0
        if sys.platform.startswith("linux"):
            with open("/proc/stat", encoding="ascii") as handle:
                for line in handle:
                    if line.startswith("btime "):
                        return float(line.split()[1])
    except (OSError, AttributeError, ValueError, subprocess.SubprocessError):
        pass
    return None


def started_epoch(job):
    try:
        return datetime.datetime.fromisoformat(job.get("run_started_at") or job["started_at"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return None


SCAN_CAP = 20000
SCAN_INTERVAL = 60
CPU_GROWTH_MIN = 0.5
JOBS_REPORT_MAX = 32
SCAN_SKIP = frozenset((".git", "node_modules", ".venv", "dist"))


def parse_cpu_time(text):
    """Seconds from a `ps -o time` value: MM:SS, MM:SS.ss, HH:MM:SS or D-HH:MM:SS. None if it is not one."""
    if not isinstance(text, str):
        return None
    match = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)", text.strip())
    if not match:
        return None
    days, hours, minutes, seconds = match.groups()
    return int(days or 0) * 86400 + int(hours or 0) * 3600 + int(minutes) * 60 + float(seconds)


def group_cpu_map(run=None):
    """{pgid: CPU seconds so far, summed over the group} for every process, from one `ps` call (no psutil).
    None if unknown."""
    if os.name == "nt":
        return None
    out = (run or run_capped)(["ps", "-A", "-o", "pgid=,time="])
    if out is None:
        return None
    totals = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        seconds = parse_cpu_time(parts[1])
        if seconds is not None:
            totals[int(parts[0])] = totals.get(int(parts[0]), 0.0) + seconds
    return totals


def group_cpu_seconds(pgid, run=None):
    """CPU seconds used so far by one process group, or None if unknown."""
    if not isinstance(pgid, int) or pgid <= 1:
        return None
    totals = group_cpu_map(run)
    return None if totals is None else totals.get(pgid, 0.0)


def scan_worktree(root, cap):
    """(newest mtime, entries seen, capped) for a worktree. Never follows symlinks, so it cannot leave the root;
    skips .git, node_modules, .venv and dist; stops after `cap` entries. A root that is itself a symlink is not
    scanned (reported as capped, so file activity is ignored)."""
    if os.path.islink(root):
        return 0.0, 0, True
    newest, count = 0.0, 0
    stack = [str(root)]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    count += 1
                    if count > cap:
                        return newest, count, True
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name not in SCAN_SKIP:
                                stack.append(entry.path)
                            continue
                        newest = max(newest, entry.stat(follow_symlinks=False).st_mtime)
                    except OSError:
                        continue
        except OSError:
            continue
    return newest, count, False


def agent_search_path():
    home = Path.home()
    dirs = [
        home / ".local/bin", home / ".claude/local", home / ".npm-global/bin",
        home / ".bun/bin", home / ".cargo/bin", home / ".volta/bin", home / ".opencode/bin",
        Path("/opt/homebrew/bin"), Path("/usr/local/bin"),
    ]
    dirs.extend(Path(item) for item in glob.glob(str(home / ".nvm/versions/node/*/bin")))
    return os.pathsep.join([os.environ.get("PATH", "")] + [str(item) for item in dirs])


# Bundled Codex CLI locations, tried in order (ChatGPT.app first, legacy Codex.app second).
CODEX_BUNDLED = (
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
    "/Applications/Codex.app/Contents/Resources/codex",
)


OPENCODE_MINUTES = 20
OPENCODE_KINDS = ("build", "fix", "map", "audit")
# The fleet's own OpenCode policy, shipped with the runner (onboard.sh/.ps1 embed this file), so it applies whatever
# the target repo's opencode.json says. v2.4.3 names (checked with `opencode debug config` 2026-12-02): `update`,
# `policies` (provider.use), `permissions`, `agents.title.model`; the legacy `autoupdate`, `enabled_providers`,
# `permission`, `small_model` are only migrated. tests/test_runner_opencode.py keeps /opencode.json identical to this.
OPENCODE_POLICY = json.loads(r'''
{
  "$schema": "https://opencode.ai/config.json",
  "model": "opencode/deepseek-v4.1-flash",
  "update": "disable",
  "share": "disabled",
  "permissions": [
    {
      "action": "webfetch",
      "resource": "*",
      "effect": "deny"
    },
    {
      "action": "read",
      "resource": "*",
      "effect": "allow"
    },
    {
      "action": "read",
      "resource": "*.env",
      "effect": "deny"
    },
    {
      "action": "read",
      "resource": ".env*",
      "effect": "deny"
    },
    {
      "action": "read",
      "resource": "**/.env*",
      "effect": "deny"
    },
    {
      "action": "read",
      "resource": "*credentials*",
      "effect": "deny"
    },
    {
      "action": "read",
      "resource": "*.pem",
      "effect": "deny"
    },
    {
      "action": "read",
      "resource": "*.key",
      "effect": "deny"
    },
    {
      "action": "edit",
      "resource": "*",
      "effect": "allow"
    },
    {
      "action": "edit",
      "resource": "*.env",
      "effect": "deny"
    },
    {
      "action": "edit",
      "resource": ".env*",
      "effect": "deny"
    },
    {
      "action": "edit",
      "resource": "**/.env*",
      "effect": "deny"
    },
    {
      "action": "edit",
      "resource": "*credentials*",
      "effect": "deny"
    },
    {
      "action": "edit",
      "resource": "*.pem",
      "effect": "deny"
    },
    {
      "action": "edit",
      "resource": "*.key",
      "effect": "deny"
    },
    {
      "action": "shell",
      "resource": "*",
      "effect": "deny"
    },
    {
      "action": "shell",
      "resource": "git status*",
      "effect": "allow"
    },
    {
      "action": "shell",
      "resource": "git diff*",
      "effect": "allow"
    },
    {
      "action": "shell",
      "resource": "git log*",
      "effect": "allow"
    },
    {
      "action": "shell",
      "resource": "git add*",
      "effect": "allow"
    },
    {
      "action": "shell",
      "resource": "git commit*",
      "effect": "allow"
    },
    {
      "action": "shell",
      "resource": "ls*",
      "effect": "allow"
    },
    {
      "action": "shell",
      "resource": "python3 -m unittest*",
      "effect": "allow"
    },
    {
      "action": "shell",
      "resource": "python3 -m pytest*",
      "effect": "allow"
    },
    {
      "action": "shell",
      "resource": "uv run*",
      "effect": "allow"
    },
    {
      "action": "shell",
      "resource": "git push*",
      "effect": "deny"
    },
    {
      "action": "shell",
      "resource": "git remote*",
      "effect": "deny"
    },
    {
      "action": "shell",
      "resource": "git config*",
      "effect": "deny"
    }
  ],
  "policies": [
    {
      "action": "provider.use",
      "resource": "*",
      "effect": "deny"
    },
    {
      "action": "provider.use",
      "resource": "opencode",
      "effect": "allow"
    },
    {
      "action": "mcp.use",
      "resource": "*",
      "effect": "deny"
    },
    {
      "action": "skill.use",
      "resource": "*",
      "effect": "deny"
    },
    {
      "action": "plugin.use",
      "resource": "*",
      "effect": "deny"
    },
    {
      "action": "websearch.use",
      "resource": "*",
      "effect": "deny"
    }
  ],
  "agents": {
    "title": {
      "model": "opencode/deepseek-v4.1-flash"
    }
  }
}
''')
OPENCODE_MAX_COST_USD = 1.0
# docs/SPEC-opencode-map.md M4: a map is read-only. `plan` is OpenCode's read-only agent (verified with
# `opencode run --help` and `opencode debug agents`, v2.4.3, docs/OPENCODE.md); the permission block below adds to it
# and the post-run `git status` check (M5) is the backstop.
OPENCODE_MAP_AGENT = "plan"
OPENCODE_MAP_MAX_FILES = 2000


def _opencode_map_policy():
    """The fleet policy with shell, edit and browser denied. A map keeps OpenCode's own read, glob, grep and list
    tools; no shell at all, because a prefix allow such as `rg*` also matches `rg x; git push` (Codex review
    2026-12-02). `edit` covers writes too (`opencode debug agents` lists no separate write action)."""
    policy = json.loads(json.dumps(OPENCODE_POLICY))
    kept = [rule for rule in policy["permissions"] if rule["action"] not in ("edit", "shell")]
    kept += [{"action": action, "resource": "*", "effect": "deny"} for action in ("edit", "shell", "browser")]
    policy["permissions"] = kept
    return policy


OPENCODE_MAP_POLICY = _opencode_map_policy()
OPENCODE_ENV_DROP = ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GH_TOKEN", "GITHUB_TOKEN")
OPENCODE_FAILURES = (
    ("credit", re.compile(r"insufficient[ _-]*(?:credit|balance|funds)|\b402\b|payment required|out of credit|"
                          r"no credit", re.IGNORECASE)),
    ("auth", re.compile(r"unauthori[sz]ed|\b401\b|\b403\b|invalid[ _-]*(?:api[ _-]*)?key|not logged in|"
                        r"authentication|auth(?:orization)? (?:failed|error)|opencode auth login", re.IGNORECASE)),
)


def opencode_project_config_problem(cwd):
    """Why a worktree's own OpenCode config can't be trusted, or None. A repo's `.opencode/` (plugins, skills, MCP
    servers, commands) or an `opencode.json(c)` that isn't the fleet's own file could load code before any
    permission applies. Looked for in the working directory and every parent up to the git root (the docs say outer
    directories rank above inner ones; that the CLI stops searching at the git root is UNVERIFIED, hence a
    worktree-less path is scanned up to, not including, the home directory). Only a file equal to OPENCODE_POLICY passes."""
    try:
        here = Path(cwd).resolve()
        home = Path.home().resolve()
    except OSError as exc:
        return "can't resolve %s (%s)" % (cwd, error_line(exc, 80))
    for directory in [here, *here.parents]:
        if directory == home and directory != here:
            break
        if os.path.lexists(directory / ".opencode"):
            return "%s exists" % (directory / ".opencode")
        for name in ("opencode.json", "opencode.jsonc"):
            path = directory / name
            if not os.path.lexists(path):
                continue
            try:
                same = json.loads(path.read_text(encoding="utf-8")) == OPENCODE_POLICY
            except (OSError, ValueError):
                same = False
            if not same:
                return "%s is not the fleet's own opencode.json" % path
        if os.path.lexists(directory / ".git"):
            break
    return None


def opencode_model(model):
    """`deepseek-v4.1-flash` is Zen's `opencode/deepseek-v4.1-flash`; an already-qualified `x/y` passes through."""
    model = (model or "deepseek-v4.1-flash").strip()
    return model if "/" in model else "opencode/" + model


def opencode_failure(text):
    """auth / credit / provider_error for a failed opencode run's text (credit is checked before auth)."""
    for name, pattern in OPENCODE_FAILURES:
        if pattern.search(text or ""):
            return name
    return "provider_error"


def find_agents(ollama_url, ollama_up=None):
    """`ollama_up` from the metrics thread's cache skips the inline probe (docs/SPEC-live-monitor.md 4.1)."""
    search = agent_search_path()
    codex = shutil.which("codex", path=search)
    if not codex:
        codex = next((c for c in CODEX_BUNDLED if os.path.isfile(c) and os.access(c, os.X_OK)), None)
    claude = shutil.which("claude", path=search)
    if not claude:
        # Claude Code bundled with the Claude desktop app (newest install first).
        bundled = glob.glob(str(Path.home() / "Library/Application Support/Claude/claude-code/*/*/claude.app/Contents/MacOS/claude"))
        bundled = [p for p in bundled if os.access(p, os.X_OK)]
        claude = max(bundled, key=os.path.getmtime) if bundled else None
    opencode = shutil.which("opencode", path=search)
    if not opencode:  # the installer's own location, not on the runner's PATH (docs/SPEC-opencode-builder.md)
        own = Path.home() / ".opencode/bin/opencode"
        opencode = str(own) if own.is_file() and os.access(own, os.X_OK) else None
    agents = {
        "claude": claude,
        "codex": codex,
        "opencode": opencode,
        "ollama": None,
    }
    if ollama_up is not None:
        agents["ollama"] = ollama_url.rstrip("/") if ollama_up else None
        return agents
    try:
        with urllib.request.urlopen(ollama_url.rstrip("/") + "/api/tags", timeout=1) as response:
            if 200 <= response.status < 300:
                agents["ollama"] = ollama_url.rstrip("/")
    except (OSError, urllib.error.URLError):
        pass
    return agents


# ---------- machine metrics and heartbeats (docs/SPEC-live-monitor.md 4.1, 12.1) ----------

METRICS_SECONDS = 15
METRICS_COMMAND_TIMEOUT = 3
NODE_ID = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


def run_capped(argv, timeout=METRICS_COMMAND_TIMEOUT):
    """A command's stdout, or None when it fails, isn't there or runs over (the child is killed)."""
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                text=True, errors="replace")
    except OSError:
        return None
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        return None
    return out if proc.returncode == 0 else None


def parse_vm_stat(text):
    """macOS memory used in GB: active + wired + compressed pages, with the page size from vm_stat's header."""
    if not text:
        return None
    size = re.search(r"page size of (\d+) bytes", text)
    if not size:
        return None
    pages = {}
    for name, key in (("Pages active", "active"), ("Pages wired down", "wired"),
                      ("Pages occupied by compressor", "compressed")):
        found = re.search(re.escape(name) + r":\s+(\d+)", text)
        if not found:
            return None
        pages[key] = int(found.group(1))
    return sum(pages.values()) * int(size.group(1)) / 1e9


def parse_swapusage(text):
    """`sysctl vm.swapusage`: the used swap in GB."""
    found = re.search(r"used\s*=\s*([\d.]+)([KMGT])", text or "")
    if not found:
        return None
    scale = {"K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12}[found.group(2)]
    return float(found.group(1)) * scale * (1.024 ** {"K": 1, "M": 2, "G": 3, "T": 4}[found.group(2)]) / 1e9


def parse_meminfo(text):
    """Linux /proc/meminfo: (total GB, used GB, swap used GB)."""
    values = {}
    for line in (text or "").splitlines():
        name, _, rest = line.partition(":")
        number = rest.strip().split(" ")[0]
        if number.isdigit():
            values[name] = int(number) * 1024 / 1e9
    total, available = values.get("MemTotal"), values.get("MemAvailable")
    swap = (values["SwapTotal"] - values["SwapFree"]) if "SwapTotal" in values and "SwapFree" in values else None
    return total, (total - available) if total is not None and available is not None else None, swap


def ollama_status(ollama_url, timeout=METRICS_COMMAND_TIMEOUT):
    """{"up", "loaded"}: Ollama answering /api/tags (the same probe as before), and the models it has in memory
    (/api/ps; an Ollama without it is still up, with nothing listed)."""
    base = ollama_url.rstrip("/")
    try:
        with urllib.request.urlopen(base + "/api/tags", timeout=timeout) as response:
            if not 200 <= response.status < 300:
                return {"up": False, "loaded": []}
    except (OSError, ValueError, urllib.error.URLError):
        return {"up": False, "loaded": []}
    try:
        with urllib.request.urlopen(base + "/api/ps", timeout=timeout) as response:
            body = json.loads(response.read() or b"{}")
        loaded = [m.get("name") or m.get("model") for m in body.get("models") or [] if isinstance(m, dict)]
        return {"up": True, "loaded": sorted(m for m in loaded if isinstance(m, str))}
    except (OSError, ValueError, urllib.error.URLError, AttributeError):
        return {"up": True, "loaded": []}


def collect_metrics(root, ollama_url, run=run_capped, read=None, ollama=ollama_status, platform=None):
    """One collection: numbers or None (never a guess). Windows gets disk, cores and Ollama only."""
    platform = platform or sys.platform
    out = {"mem_total_gb": None, "mem_used_gb": None, "swap_used_gb": None, "disk_free_gb": None, "load5": None,
           "cores": os.cpu_count()}
    try:
        out["disk_free_gb"] = round(free_disk_gb(root), 1)
    except OSError:
        pass
    if platform == "darwin":
        total = run(["sysctl", "-n", "hw.memsize"])
        try:
            out["mem_total_gb"] = round(int(total.strip()) / 1e9, 1) if total else None
        except ValueError:
            pass
        used = parse_vm_stat(run(["vm_stat"]))
        out["mem_used_gb"] = round(used, 1) if used is not None else None
        swap = parse_swapusage(run(["sysctl", "vm.swapusage"]))
        out["swap_used_gb"] = round(swap, 2) if swap is not None else None
    elif platform.startswith("linux"):
        try:
            text = read("/proc/meminfo") if read else Path("/proc/meminfo").read_text()
        except OSError:
            text = ""
        total, used, swap = parse_meminfo(text)
        out.update({k: round(v, 2) if v is not None else None
                    for k, v in (("mem_total_gb", total), ("mem_used_gb", used), ("swap_used_gb", swap))})
    if hasattr(os, "getloadavg"):
        try:
            out["load5"] = round(os.getloadavg()[1], 2)
        except OSError:
            pass
    out["ollama"] = ollama(ollama_url)
    return out


class MetricsCollector:
    """Collects in a daemon thread every METRICS_SECONDS; /health serves the cache with its age, so a slow or
    swapping machine never slows /health down."""
    def __init__(self, root, ollama_url, collect=None, interval=METRICS_SECONDS):
        self.root, self.ollama_url, self.interval = root, ollama_url, interval
        self.collect = collect or (lambda: collect_metrics(self.root, self.ollama_url))
        self.lock = threading.Lock()
        self.values, self.at = None, None

    def once(self):
        values = self.collect()
        with self.lock:
            self.values, self.at = values, time.monotonic()

    def run_forever(self):
        while True:
            try:
                self.once()
            except Exception:  # keep collecting whatever happens
                pass
            time.sleep(self.interval)

    def start(self):
        threading.Thread(target=self.run_forever, name="metrics", daemon=True).start()
        return self

    def snapshot(self):
        with self.lock:
            if self.values is None:
                return None
            return dict(self.values, age_s=round(time.monotonic() - self.at, 1))


# ---------- firewall posture (docs/SPEC-networking.md 5.2): read-only observation, never a change ----------

RUNNER_PORT = 11436
ENGINE_PORTS = (11434, 11435, 12434)  # Ollama, the retired inventory server, Docker Model Runner
POSTURE_SECONDS = 60
POSTURE_TIMEOUT = 3
POSTURE_MIN_GAP = 5  # "check now" never re-runs the commands more often than this
SOCKETFILTER = "/usr/libexec/ApplicationFirewall/socketfilterfw"
POSTURE_RULES_TIMEOUT = 10  # `netsh ... show rule name=all` can be slow on hosts with many rules
# Absolute paths: a launchd or service PATH often lacks /usr/sbin, which would leave the status unknown forever.
_SYSTEM32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
LSOF = ("/usr/sbin/lsof", "-nP", "-iTCP", "-sTCP:LISTEN")
SS = ("/usr/bin/ss", "-ltn")
NETSTAT4 = (os.path.join(_SYSTEM32, "netstat.exe"), "-ano", "-p", "tcp")
NETSTAT6 = (os.path.join(_SYSTEM32, "netstat.exe"), "-ano", "-p", "tcpv6")  # `-p tcp` lists IPv4 only
PFCTL = ("/sbin/pfctl", "-s", "info")  # reading /dev/pf needs root; as a normal user this stays unreadable
NETSH = os.path.join(_SYSTEM32, "netsh.exe")
NETSH_PROFILES = (NETSH, "advfirewall", "show", "allprofiles", "state")
NETSH_RULES = (NETSH, "advfirewall", "firewall", "show", "rule", "name=all", "dir=in", "verbose")
# Windows parsing matches English netsh/netstat output ("LISTENING", "State ON", "Rule Name:"). On a localized
# Windows the text differs, parsing finds nothing and the status stays unknown (never a false pass).
# The only commands the posture collector may run. Every one only reads state; anything else is refused.
POSTURE_COMMANDS = frozenset({
    LSOF, SS, NETSTAT4, NETSTAT6, PFCTL,
    (SOCKETFILTER, "--getglobalstate"),
    NETSH_PROFILES, NETSH_RULES,
})


def read_only_runner(run):
    """Wrap a command runner so only POSTURE_COMMANDS can run through it; anything else raises."""
    def guarded(argv, timeout=POSTURE_TIMEOUT):
        if tuple(argv) not in POSTURE_COMMANDS:
            raise PermissionError("not a read-only posture command: %s" % (argv[0] if argv else ""))
        return run(list(argv), timeout=timeout)
    return guarded


def posture_unknown(detail=None):
    return {"checked_at": None, "age_s": None, "status": "unknown", "backend": "unknown",
            "runner_tailnet_only": None, "engine_loopback_only": None, "ipv6_wildcard": None,
            "details": [detail] if detail else []}


_LISTEN_ADDR = re.compile(r"(\*|\[[0-9A-Fa-f:.%a-z]+\]|\d{1,3}(?:\.\d{1,3}){3}):(\d+)(?=\s|$)")


def parse_listeners(text):
    """Listening TCP sockets as [{"addr", "port", "family"}] from lsof, ss or netstat output; None for no output."""
    if not text:
        return None
    out = []
    for line in text.splitlines():
        if "LISTEN" not in line:
            continue
        found = _LISTEN_ADDR.search(line)
        if not found:
            continue
        addr = found.group(1).strip("[]")
        family = 6 if ":" in addr or (addr == "*" and "IPv6" in line) else 4
        out.append({"addr": addr, "port": int(found.group(2)), "family": family})
    return out


def address_kind(addr):
    """loopback, wildcard, tailnet or other (a LAN or public address) for a bound address."""
    import ipaddress
    if addr in ("*", "0.0.0.0", "::"):
        return "wildcard"
    try:
        ip = ipaddress.ip_address(addr.split("%")[0])
    except ValueError:
        return "other"
    if ip.is_loopback:
        return "loopback"
    if ip in ipaddress.ip_network("100.64.0.0/10") or ip in ipaddress.ip_network("fd7a:115c:a1e0::/48"):
        return "tailnet"
    return "other"


def listener_facts(listeners, runner_port=RUNNER_PORT, engine_ports=ENGINE_PORTS):
    """{"runner_tailnet_only", "engine_loopback_only", "ipv6_wildcard", "details"}; None means not observable."""
    if listeners is None:
        return {"runner_tailnet_only": None, "engine_loopback_only": None, "ipv6_wildcard": None,
                "details": ["listening sockets not readable"]}
    details = []
    runner = [item for item in listeners if item["port"] == runner_port]
    engines = [item for item in listeners if item["port"] in engine_ports]
    watched = runner + engines
    if not runner:
        runner_ok = None
        details.append("runner port %d not seen listening" % runner_port)
    else:
        bad = [item for item in runner if address_kind(item["addr"]) not in ("tailnet", "loopback")]
        runner_ok = not bad
        if bad:
            details.append("runner port %d bound to %s" % (runner_port, ", ".join(sorted({i["addr"] for i in bad}))))
    bad_engines = [item for item in engines if address_kind(item["addr"]) != "loopback"]
    for item in sorted(bad_engines, key=lambda i: i["port"]):
        details.append("engine port %d bound to %s (not loopback)" % (item["port"], item["addr"]))
    if not engines:
        # lsof as a normal user does not list other users' sockets, so "no engine seen" proves nothing.
        details.append("no engine port seen listening (not proof of loopback-only)")
    wildcard6 = any(item["family"] == 6 and address_kind(item["addr"]) == "wildcard" for item in watched)
    if wildcard6:
        details.append("IPv6 wildcard listener on a fleet port")
    return {"runner_tailnet_only": runner_ok, "engine_loopback_only": (not bad_engines) if engines else None,
            "ipv6_wildcard": wildcard6, "details": details}


def parse_pf_info(text):
    """`pfctl -s info`: "enabled", "disabled" or None."""
    found = re.search(r"^Status:\s*(Enabled|Disabled)", text or "", re.M | re.I)
    return found.group(1).lower() if found else None


def parse_socketfilter_state(text):
    """`socketfilterfw --getglobalstate`: "enabled" (State 1 or 2), "disabled" (State 0) or None."""
    found = re.search(r"\(State\s*=\s*(\d)\)", text or "")
    if not found:
        return None
    return "enabled" if found.group(1) in ("1", "2") else "disabled"


def parse_defender_profiles(text):
    """`netsh advfirewall show allprofiles state`: {"domain": "on", ...}; empty when nothing parses."""
    out, current = {}, None
    for line in (text or "").splitlines():
        head = re.match(r"^\s*(Domain|Private|Public) Profile Settings", line, re.I)
        if head:
            current = head.group(1).lower()
            continue
        state = re.match(r"^\s*State\s+(ON|OFF)\s*$", line, re.I)
        if state and current:
            out[current] = state.group(1).lower()
    return out


def parse_defender_rules(text):
    """`netsh advfirewall firewall show rule name=all dir=in`: enabled inbound allow TCP rules as
    [{"name", "ports", "remote"}]. Only these fields are kept."""
    rules, block = [], {}

    def close():
        if (block.get("enabled", "").lower() == "yes" and block.get("action", "").lower() == "allow"
                and block.get("protocol", "").lower() in ("tcp", "any")):
            rules.append({"name": block.get("rule name", ""),
                          "ports": [p.strip() for p in block.get("localport", "").split(",") if p.strip()],
                          "remote": [r.strip() for r in block.get("remoteip", "any").split(",") if r.strip()],
                          "program": block.get("program", "any").strip()})
    for line in (text or "").splitlines():
        key, sep, value = line.partition(":")
        key = key.strip().lower()
        if key == "rule name" and sep:
            if block:
                close()
            block = {"rule name": value.strip()}
        elif sep and block and key in ("enabled", "action", "protocol", "localport", "remoteip", "program"):
            # "Program: C:\\x.exe" keeps its drive colon: partition split at the first colon only.
            block[key] = value.strip()
    if block:
        close()
    return rules


def _ports_admitted(rule_ports, wanted):
    """Which of the wanted ports a netsh LocalPort list ("Any", "80,443", "11430-11440") admits."""
    hit = set()
    for entry in rule_ports:
        if entry.lower() == "any":
            return set(wanted)
        low, _, high = entry.partition("-")
        try:
            low_n, high_n = int(low), int(high or low)
        except ValueError:
            continue
        hit |= {port for port in wanted if low_n <= port <= high_n}
    return hit


_TAILNETS = ("100.64.0.0/10", "fd7a:115c:a1e0::/48")
_ENGINE_PROGRAMS = ("ollama", "docker", "model-runner", "llama", "vllm", "lmstudio", "lm studio")


def _remote_in_tailnet(entry):
    """True only when a netsh RemoteIP entry (address, /prefix, /dotted mask or a-b range) is a single tailnet host (/32 or /128)."""
    import ipaddress
    nets = [ipaddress.ip_network(n) for n in _TAILNETS]
    try:
        if "-" in entry:
            ends = [ipaddress.ip_address(x.strip()) for x in entry.split("-", 1)]
            return ends[0] == ends[1] and any(ends[0].version == n.version and ends[0] in n for n in nets)
        net = ipaddress.ip_network(entry.strip(), strict=False)
    except ValueError:
        return False  # Any, LocalSubnet, Internet, ... are broader than the master's tailnet addresses
    if net.num_addresses != 1:
        return False  # a subnet (even the whole tailnet) is wider than the master's own host address(es)
    return any(net.version == n.version and net.subnet_of(n) for n in nets)


def defender_posture(profiles_text, rules_text, runner_port=RUNNER_PORT, engine_ports=ENGINE_PORTS):
    """(state, findings): state enabled/disabled/unknown; findings [("fail"|"warn", text)]."""
    profiles = parse_defender_profiles(profiles_text)
    if not profiles:
        return "unknown", []
    state = "enabled" if all(v == "on" for v in profiles.values()) else "disabled"
    findings = []
    if state == "disabled":
        findings.append(("warn", "Defender Firewall off for: " + ", ".join(sorted(k for k, v in profiles.items() if v != "on"))))
    if rules_text is None:
        return state, findings + [("warn", "inbound rules not readable")]
    rules = parse_defender_rules(rules_text)
    for rule in rules:
        exposed = _ports_admitted(rule["ports"], engine_ports)
        program = rule.get("program", "any").lower()
        if exposed and program not in ("any", "") and any(r.lower() == "any" for r in rule["ports"]) \
                and not any(word in program for word in _ENGINE_PROGRAMS):
            continue  # an "allow this app" rule for some other program does not open the engine's port
        if exposed:
            findings.append(("fail", "inbound allow admits engine port(s) %s (rule: %s)" % (
                ", ".join(str(p) for p in sorted(exposed)), rule["name"][:60])))
    runner_rules = [r for r in rules if runner_port in _ports_admitted(r["ports"], (runner_port,))
                    and not (r.get("program", "any").lower() not in ("any", "")
                             and any(x.lower() == "any" for x in r["ports"]))]  # app-only rules don't count
    if not runner_rules:
        findings.append(("warn", "no inbound allow rule for runner port %d" % runner_port))
    elif any(not all(_remote_in_tailnet(x) for x in r["remote"]) for r in runner_rules):
        findings.append(("warn", "runner port %d allowed from outside the master's tailnet addresses" % runner_port))
    return state, findings


def collect_posture(run, platform=None, runner_port=RUNNER_PORT, engine_ports=ENGINE_PORTS, wall=time.time):
    """One read-only observation. `run(argv, timeout=)` returns stdout or None (failure, permission denied, missing);
    it is wrapped so nothing outside POSTURE_COMMANDS can run. Unreadable things stay unknown, never inferred."""
    platform = platform or sys.platform
    run = read_only_runner(run)
    if platform == "darwin":
        listing = run(list(LSOF))
    elif platform.startswith("win"):
        v4, v6 = run(list(NETSTAT4)), run(list(NETSTAT6))
        # Both families must be readable: an unreadable IPv6 table could hide a [::] listener.
        listing = None if (not v4 or v6 is None) else v4 + "\n" + v6
    else:
        listing = run(list(SS))
    facts = listener_facts(parse_listeners(listing), runner_port, engine_ports)
    details, findings, backend = list(facts["details"]), [], "unknown"
    if platform == "darwin":
        pf = parse_pf_info(run(list(PFCTL)))
        app = parse_socketfilter_state(run([SOCKETFILTER, "--getglobalstate"]))
        details.append("pf: %s" % (pf or "unreadable"))
        details.append("application firewall: %s" % (app or "unreadable"))
        if pf == "enabled":
            state, backend = "enabled", "macos-pf"
            findings.append(("warn", "pf rules not inspected (needs root); enabled alone does not prove ports are closed"))
        elif app == "enabled":
            state, backend = "enabled", "macos-application-firewall"
            findings.append(("warn", "application firewall cannot restrict by source address; tailnet ACL is primary"))
        elif pf == "disabled" and app == "disabled":
            state, backend = "disabled", "macos-pf"
            findings.append(("warn", "no host firewall enabled"))
        elif pf is None and app == "disabled":
            state, backend = "disabled", "macos-application-firewall"
            findings.append(("warn", "application firewall off and pf unreadable"))
        else:
            state = "unknown"
    elif platform.startswith("win"):
        state, findings = defender_posture(
            run(list(NETSH_PROFILES)),
            run(list(NETSH_RULES), timeout=POSTURE_RULES_TIMEOUT),
            runner_port, engine_ports)
        backend = "windows-defender" if state != "unknown" else "unknown"
        if state == "unknown":
            details.append("Defender Firewall state unreadable")
    else:
        state = "unknown"
        details.append("no firewall collector for this platform")
    details.extend(text for _, text in findings)
    if (facts["runner_tailnet_only"] is False or facts["engine_loopback_only"] is False
            or facts["ipv6_wildcard"] or any(level == "fail" for level, _ in findings)):
        status = "fail"
    elif (state == "unknown" or facts["runner_tailnet_only"] is None or facts["engine_loopback_only"] is None
          or facts["ipv6_wildcard"] is None):
        status = "unknown"
    elif state == "disabled" or findings:
        status = "warn"
    else:
        status = "pass"
    return {"checked_at": wall(), "age_s": 0.0, "status": status, "backend": backend,
            "runner_tailnet_only": facts["runner_tailnet_only"], "engine_loopback_only": facts["engine_loopback_only"],
            "ipv6_wildcard": facts["ipv6_wildcard"], "details": details[:12]}


class PostureCollector:
    """Collects off the request path every POSTURE_SECONDS; /health serves the cache with its age. `check_now` is the
    controller's read-only refresh; it runs only the allowlisted read commands."""
    def __init__(self, run=None, platform=None, runner_port=RUNNER_PORT, engine_ports=ENGINE_PORTS,
                 interval=POSTURE_SECONDS, wall=time.time, mono=time.monotonic):
        self.run = run or run_capped
        self.platform, self.runner_port, self.engine_ports = platform, runner_port, engine_ports
        self.interval, self.wall, self.mono = interval, wall, mono
        self.lock = threading.Lock()
        self.run_lock = threading.Lock()  # one collection at a time (background thread vs "check now")
        self.values, self.at = None, None

    def once(self):
        with self.run_lock:
            return self._collect()

    def _collect(self):
        try:
            values = collect_posture(self.run, self.platform, self.runner_port, self.engine_ports, self.wall)
        except Exception as exc:  # a permission error or odd output must never stop collection
            values = posture_unknown("collector error: %s" % exc.__class__.__name__)
            values["checked_at"], values["age_s"] = self.wall(), 0.0
        with self.lock:
            self.values, self.at = values, self.mono()
        return self.snapshot()

    def check_now(self):
        with self.run_lock:
            with self.lock:
                recent = self.at is not None and self.mono() - self.at < POSTURE_MIN_GAP
            return self.snapshot() if recent else self._collect()

    def run_forever(self):
        while True:
            self.once()
            time.sleep(self.interval)

    def start(self):
        threading.Thread(target=self.run_forever, name="posture", daemon=True).start()
        return self

    def snapshot(self):
        with self.lock:
            if self.values is None:
                return posture_unknown("not collected yet")
            return dict(self.values, age_s=round(self.mono() - self.at, 1))


def allowed_controller(url):
    """https anywhere; plain http only to a loopback or tailnet address (12.1)."""
    import ipaddress
    try:
        parsed = urlparse(url)
    except (TypeError, ValueError):
        return False
    host = (parsed.hostname or "").lower()
    if not host or parsed.scheme not in ("http", "https") or parsed.username or parsed.password:
        return False
    if parsed.scheme == "https":
        return True
    if host == "localhost" or host.endswith(".ts.net"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address in ipaddress.ip_network("100.64.0.0/10")


def sign_heartbeat(token, node_id, ts, body):
    message = "%s\n%d\n%s" % (node_id, int(ts), hashlib.sha256(body).hexdigest())
    return hmac.new(token.encode(), message.encode(), hashlib.sha256).hexdigest()


class Heartbeat:
    """Pushes the cached /health to the controller about every 10 s, signed with the runner token (the token itself
    never goes on the wire). Needs `controller` in runner.json and the node id the controller told us."""
    def __init__(self, manager, token, report, interval=10.0, jitter=2.0, post=None):
        self.manager, self.token, self.report = manager, token, report
        self.interval, self.jitter = interval, jitter
        self.post = post or self._post
        self.stop = threading.Event()  # set to end run_forever; also what the loop waits on between beats

    def ready(self):
        url = getattr(self.manager, "controller_url", None)
        return bool(url and self.token and getattr(self.manager, "node_id", None))

    @staticmethod
    def _post(url, body, headers):
        request = urllib.request.Request(url, data=body, method="POST", headers=headers)
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status

    def beat(self, now=None):
        """One push; False when it isn't configured yet or the controller didn't take it."""
        if not self.ready():
            return False
        body = json.dumps(self.report()).encode()
        ts = int(time.time() if now is None else now)
        node_id = self.manager.node_id
        headers = {"Content-Type": "application/json", "X-Fleet-Node": node_id, "X-Fleet-Ts": str(ts),
                   "X-Fleet-Sig": sign_heartbeat(self.token, node_id, ts, body)}
        try:
            return 200 <= self.post(self.manager.controller_url.rstrip("/") + "/api/nodes/heartbeat", body, headers) < 300
        except Exception:  # an unreachable or refusing controller: the poll is the fallback
            return False

    def next_delay(self):
        return max(1.0, self.interval + (secrets.randbelow(2001) / 1000.0 - 1.0) * self.jitter)

    def run_forever(self):
        while not self.stop.wait(self.next_delay()):
            try:
                self.beat()
            except Exception:  # a failing report must not end the thread: the next beat tries again
                pass

    def start(self):
        threading.Thread(target=self.run_forever, name="heartbeat", daemon=True).start()
        return self


class JobManager:
    def __init__(self, fleet_dir, ollama_url):
        self.root = Path(fleet_dir).expanduser().resolve()
        self.jobs_dir = self.root / "jobs"
        self.worktrees_dir = self.root / "worktrees"
        self.ollama_url = ollama_url.rstrip("/")
        self.lock = threading.RLock()
        git_version_check()  # decided once here, so a launch never depends on running git
        self.jobs = {}
        self.gate_threads = set()
        self.gate_timeout = gate_timeout_seconds()  # tests replace this with a short value
        self.clock = time.time  # runner clock for idle_s; tests replace these three
        self.cpu_probe = group_cpu_map  # one call per jobs report: {pgid: cpu_s}
        self.scan_cap = SCAN_CAP
        self.activity = {}
        self.activity_lock = threading.Lock()
        self.root.mkdir(parents=True, exist_ok=True)
        self.jobs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.worktrees_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        config_path = self.root / "runner.json"
        if not config_path.exists():
            atomic_json(config_path, {"max_mode": "auto-edit"}, 0o600)
        config = read_json(config_path, {})
        if not isinstance(config, dict):
            config = {}
        self.max_mode = config.get("max_mode", "auto-edit")
        if self.max_mode not in MODE_RANK:
            self.max_mode = "auto-edit"
        self.allowed_roots = self._path_list(config.get("allowed_roots"))
        configured_denied = self._path_list(config.get("denied_paths"))
        self.denied_paths = [str(self.root)] + [str(Path.home() / item) for item in BUILTIN_DENIED]
        self.denied_paths.extend(configured_denied)
        profiles = config.get("gate_profiles")
        self.gate_profiles = {}
        if isinstance(profiles, dict):
            for name, argv in profiles.items():
                if (isinstance(name, str) and GATE_PROFILE.fullmatch(name)
                        and isinstance(argv, list) and argv
                        and all(isinstance(item, str) and item for item in argv)):
                    self.gate_profiles[name] = list(argv)
        self.allow_raw_gates = config.get("allow_raw_gates", False)
        if not isinstance(self.allow_raw_gates, bool):
            self.allow_raw_gates = False
        max_jobs = config.get("max_jobs", 2)
        self.max_jobs = max_jobs if isinstance(max_jobs, int) and not isinstance(max_jobs, bool) and max_jobs > 0 else 2
        silent_tool_calls = config.get("silent_tool_heartbeat_calls", 8)
        self.silent_tool_heartbeat_calls = (silent_tool_calls
                                            if isinstance(silent_tool_calls, int)
                                            and not isinstance(silent_tool_calls, bool)
                                            and silent_tool_calls > 0 else 8)
        max_minutes = config.get("max_job_minutes", 120)
        self.max_job_minutes = (float(max_minutes)
                                if isinstance(max_minutes, (int, float)) and not isinstance(max_minutes, bool)
                                and math.isfinite(max_minutes) and max_minutes > 0 else 120.0)
        power = config.get("power") if isinstance(config.get("power"), dict) else {}
        minimum = power.get("min_battery_pct", 30)
        self.min_battery_pct = (minimum if isinstance(minimum, int) and not isinstance(minimum, bool)
                                and 0 <= minimum <= 100 else 30)
        network = config.get("network") if isinstance(config.get("network"), dict) else {}
        self.network = {"agents": "allow" if network.get("agents") == "allow" else "deny"}
        models = config.get("models") if isinstance(config.get("models"), dict) else {}
        remote = models.get("remote_management", False)
        disk = models.get("disk_reserve_gb", 8)
        ram = models.get("ram_reserve_gb", 4)
        loaded = models.get("max_loaded", 1)
        residency = models.get("keep_alive", {})
        if not isinstance(residency, dict):
            residency = {}

        def keep_alive_map(name, value):
            if not isinstance(value, dict):
                if value is not None:
                    print("runner.json models.keep_alive.%s ignored: expected an object" % name, file=sys.stderr)
                return {}
            out = {}
            for key, duration in value.items():
                if isinstance(key, str) and valid_keep_alive(duration):
                    out[key] = duration
                else:
                    print("runner.json models.keep_alive.%s[%r] ignored: invalid keep_alive %r" %
                          (name, key, duration), file=sys.stderr)
            return out

        default_keep_alive = residency.get("default", "30m")
        if not valid_keep_alive(default_keep_alive):
            print("runner.json models.keep_alive.default ignored: invalid keep_alive %r" % default_keep_alive,
                  file=sys.stderr)
            default_keep_alive = "30m"

        self.models_config = {
            "remote_management": remote if isinstance(remote, bool) else False,
            "disk_reserve_gb": (float(disk) if isinstance(disk, (int, float)) and not isinstance(disk, bool)
                                and math.isfinite(disk) and disk >= 0 else 8),
            "ram_reserve_gb": (float(ram) if isinstance(ram, (int, float)) and not isinstance(ram, bool)
                               and math.isfinite(ram) and ram >= 0 else 4),
            "max_loaded": loaded if isinstance(loaded, int) and not isinstance(loaded, bool) and loaded > 0 else 1,
            # Ollama controls actual concurrency. max_loaded_models is deliberately
            # informational only; it documents the intended node capacity.
            "max_loaded_models": models.get("max_loaded_models"),
            "keep_alive": {
                "default": default_keep_alive,
                "roles": keep_alive_map("roles", residency.get("roles")),
                "models": keep_alive_map("models", residency.get("models")),
            },
        }
        engines = config.get("engines") if isinstance(config.get("engines"), dict) else {}
        dmr = engines.get("dmr") if isinstance(engines.get("dmr"), dict) else {}
        self.engine_adapters = {}
        self.engine_config = {"ollama": {"enabled": True, "base_url": self.ollama_url}}
        if dmr.get("enabled") is True:
            base_url = loopback_base_url(dmr.get("base_url", DMR_DEFAULT_URL))
            self.engine_config["dmr"] = {"enabled": True, "base_url": base_url}
            self.engine_adapters["dmr"] = OpenAIEngine(base_url)
        self.profile_config = self._profiles_from(config.get("profiles"))
        self.request_context = threading.local()
        controller = config.get("controller")
        self.controller_url = controller if isinstance(controller, str) and allowed_controller(controller) else None
        if isinstance(controller, str) and not self.controller_url:
            print("runner.json controller %r ignored: use https, or http to a loopback or tailnet address"
                  % controller, file=sys.stderr)
        self.node_id = None  # learned from the controller's token-checked polls (X-Fleet-Node-Id)
        self.metrics = None  # a MetricsCollector, started by main()
        self.agents = find_agents(self.ollama_url)
        self.model_manager = ModelManager(self.root, self.ollama_url, self.models_config)
        self._load_jobs()

    def engine_catalog(self, refresh=True):
        out = {}
        for name, adapter in self.engine_adapters.items():
            out[name] = adapter.refresh() if refresh else adapter.snapshot()
        return out

    @staticmethod
    def _path_list(value):
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            return []
        return [item for item in value if os.path.isabs(os.path.expanduser(item))]

    @staticmethod
    def _comparable(path):
        value = os.path.normcase(os.path.realpath(os.path.expanduser(path)))
        return value.casefold() if sys.platform in ("darwin", "win32") else value

    @classmethod
    def _within(cls, path, parent):
        path, parent = cls._comparable(path), cls._comparable(parent)
        try:
            return os.path.commonpath([path, parent]) == parent
        except (ValueError, OSError):
            return False

    def audit(self, event, detail):
        record = {"ts": now(), "event": event, "detail": str(detail),
                  "remote": getattr(self.request_context, "remote", "")}
        path = self.root / "audit.jsonl"
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        finally:
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass

    def keep_alive_for(self, job):
        """The node-local residency value for an Ollama job; a model override wins."""
        residency = self.models_config["keep_alive"]
        model = job.get("model")
        role = job.get("kind")
        return (residency["models"].get(model)
                or residency["roles"].get(role)
                or residency["default"])

    def check_path(self, value, policy=None):
        expanded = os.path.expanduser(value) if isinstance(value, str) else ""
        if not expanded or not os.path.isabs(expanded):
            raise HttpError(400, "path must be absolute")
        resolved = os.path.realpath(expanded)
        if not os.path.isdir(resolved):
            raise HttpError(400, "path does not exist or is not a directory")
        allowed = any(self._within(resolved, root) for root in self.allowed_roots)
        denied = any(self._within(resolved, path) or self._within(path, resolved) for path in self.denied_paths)
        filesystem = (policy or {}).get("filesystem") or {}
        policy_roots = filesystem.get("allowed_roots")
        if policy_roots is not None:
            allowed = allowed and any(self._within(resolved, root) for root in policy_roots)
        policy_denied = filesystem.get("denied") or []
        denied = denied or any(self._within(resolved, path) or self._within(path, resolved)
                               for path in policy_denied)
        if not allowed or denied:
            self.audit("path_denied", "requested path was outside node policy")
            raise HttpError(403, "path not allowed by this node's runner policy")
        return resolved

    def _review_worktree(self, value, mode):
        """`value` when it is exactly the worktree of one of this runner's jobs and the new job is read-only."""
        if mode != "read-only" or not isinstance(value, str):
            return None
        expanded = os.path.expanduser(value)
        if not os.path.isabs(expanded) or not os.path.isdir(expanded):
            return None
        resolved = os.path.realpath(expanded)
        for job in list(self.jobs.values()):
            if job.get("worktree") and job.get("cwd") and self._comparable(job["cwd"]) == self._comparable(resolved):
                self.audit("review_worktree", "read-only review of job " + job["id"])
                return resolved
        return None

    def _check_git_common_dir(self, repo, policy=None):
        found = subprocess.run(
            ["git", "-C", repo, "rev-parse", "--git-common-dir"], capture_output=True,
            text=True, timeout=15,
        )
        if found.returncode == 0:
            common = found.stdout.strip()
            if not os.path.isabs(common):
                common = os.path.join(repo, common)
            self.check_path(common, policy)

    def _gate(self, value, args):
        if not value:
            if args not in (None, []):
                self.audit("gate_denied", "gate_args supplied without a gate")
                raise HttpError(400, "gate_args need a gate profile")
            return None
        if not isinstance(value, str):
            self.audit("gate_denied", "gate was not a string")
            raise HttpError(400, "gate must be a profile name")
        if args is None:
            args = []
        if (not isinstance(args, list) or len(args) > 20
                or any(not isinstance(item, str) or not GATE_ARG.fullmatch(item)
                       or os.path.isabs(item) or ".." in item.split("/") for item in args)):
            self.audit("gate_denied", "invalid gate_args")
            raise HttpError(400, "invalid gate_args")
        if value in self.gate_profiles:
            argv = self.gate_profiles[value] + args
            executable = shutil.which(argv[0], path=agent_search_path())
            if not executable:
                self.audit("gate_denied", "gate profile executable was unavailable")
                raise HttpError(400, "gate profile executable is unavailable")
            argv[0] = executable
            return {"profile": value, "argv": argv, "raw": False, "cmd": shlex.join(argv),
                    "state": "pending", "exit_code": None, "output_tail": "", "commit": None}
        if self.allow_raw_gates and not args:
            return {"profile": None, "argv": None, "raw": True, "cmd": value,
                    "state": "pending", "exit_code": None, "output_tail": "", "commit": None}
        self.audit("gate_denied", "unknown gate profile")
        if GATE_PROFILE.fullmatch(value):
            raise HttpError(400, "unknown gate profile %s; raw gate commands are disabled on this node" % value)
        raise HttpError(400, "invalid gate profile; raw gate commands are disabled on this node")

    def _job_dir(self, job):
        return self.jobs_dir / job["id"]

    def _state_path(self, job):
        return self._job_dir(job) / "state.json"

    def _save(self, job):
        atomic_json(self._state_path(job), job, 0o600)

    def _load_jobs(self):
        for state_path in self.jobs_dir.glob("*/state.json"):
            job = read_json(state_path)
            if not isinstance(job, dict) or not JOB_ID.match(str(job.get("id", ""))):
                continue
            self.jobs[job["id"]] = job
        booted = boot_time()
        for job in list(self.jobs.values()):
            # After a reboot the saved pid may belong to an unrelated process: the job is lost.
            started = started_epoch(job)
            if (job.get("state") == "running" and booted and started and started < booted
                    and not (self._job_dir(job) / job.get("exit_file", "exit_code")).exists()):
                # A reboot ended every process of the old boot, and the saved pgid may be reused: signal nothing.
                job.update({"state": "lost", "ended_at": now(), "group_gone": True})
                self._parse_events_safe(job)
                self._save(job)
            try:
                self.refresh(job)
            except Exception as exc:  # one bad job must never stop the runner from starting
                self.audit("refresh_failed", "%s: %s" % (job.get("id"), error_line(exc)))
            if job["state"] == "running":
                self._start_monitor(job)
        self.recover_gates()

    def recover_gates(self):
        """A job whose agent exited and whose gate is pending/running with no live gate thread is started again once;
        the second loss records "error" (docs/SPEC-controller-intelligence.md C10c)."""
        with self.lock:
            for job in list(self.jobs.values()):
                gate = job.get("gate")
                if (job.get("state") not in ("exited", "lost", "cancelled") or not gate
                        or gate.get("state") not in ("pending", "running")
                        or job.get("id") in self.gate_threads):
                    continue
                if job.get("state") != "exited" or job.get("exit_code") != 0:
                    self._kill_stale_gate(job)
                    gate["state"] = "skipped"
                    self.audit("gate_skipped", "%s: job %s, gate settled to skipped" % (job.get("id"), job.get("state")))
                elif gate.get("restarts", 0) >= 1:
                    self._kill_stale_gate(job)
                    gate.update({"state": "error", "exit_code": None,
                                 "output_tail": "Gate lost twice: no gate process was running after a restart"})
                    self.audit("gate_lost_twice", "%s: gate lost twice, recorded as error" % job.get("id"))
                else:
                    self._kill_stale_gate(job)
                    gate["restarts"] = gate.get("restarts", 0) + 1
                    gate["state"] = "pending"
                    self._start_gate(job)
                    try:
                        self.audit("gate_restart", "%s: gate restarted (restart %s)" % (job.get("id"), gate["restarts"]))
                    except Exception:  # the gate is already started; a failed audit must not undo that
                        pass
                    continue
                self._save(job)

    def _kill_stale_gate(self, job):
        """Kill the orphaned gate group of an earlier start, only while the pgid is still that gate's process."""
        gate = job.get("gate") or {}
        pgid = gate.get("pgid")
        if not (isinstance(pgid, int) and pgid > 1):
            return
        live = proc_start(pgid)
        if live == "":
            # No process answers at that pid: the saved pgid may belong to a new group after a reboot. Kill only
            # when the gate started after this boot.
            booted, started = boot_time(), started_epoch({"started_at": gate.get("started_at")})
            if not started or (booted and started < booted):
                self.audit("kill_skipped", "%s: gate pgid %s may be reused after a reboot" % (job.get("id"), pgid))
                return
        if live is None or (live != "" and live != gate.get("pgid_start")):
            if live is not None:
                self.audit("kill_skipped", "%s: gate pgid %s is not the recorded gate" % (job.get("id"), pgid))
            return
        try:
            self._kill_group(pgid)
            if not self._wait_group_gone(pgid, 2.0):
                self.audit("group_survived", "%s: stale gate group %s is still alive" % (job.get("id"), pgid))
        except ProcessLookupError:
            pass
        except (OSError, subprocess.SubprocessError) as exc:
            self.audit("kill_failed", "%s: stale gate kill failed: %s" % (job.get("id"), error_line(exc)))

    def public(self, job):
        try:
            self.refresh(job)
        except Exception as exc:  # a dead or odd job answers with its record, never a 500 (t-253101a7)
            self.audit("refresh_failed", "%s: %s" % (job.get("id"), error_line(exc)))
        record = {key: job.get(key) for key in PUBLIC_JOB_KEYS}
        record["alive"] = self._alive(job)
        return record

    def _alive(self, job):
        """The agent process or the gate is still running (docs/SPEC-stall-reroute.md 12.2)."""
        agent = job.get("state") == "running" and process_alive(job.get("pid"))
        return bool(agent or job.get("id") in self.gate_threads)

    def _gate_alive(self, job):
        return job.get("id") in self.gate_threads

    def _activity_of(self, job, now_s, cpus=None):
        """Update and return the runtime activity record of a job. Idle time runs on the runner's clock.
        `cpus` is the {pgid: cpu_s} map of this report (None if unknown). The worktree scan runs outside the lock."""
        job_id = job["id"]
        scan_due = False
        with self.activity_lock:
            act = self.activity.get(job_id)
            if act is None:
                act = self.activity[job_id] = {"last": now_s, "src": "output", "out": None, "cpu": None,
                                               "cpu_s": None, "scan_at": None, "mtime": None}
            def touch(src):
                act["last"], act["src"] = now_s, src
            try:
                size = (self._job_dir(job) / "events.jsonl").stat().st_size
            except OSError:
                size = None
            if act["out"] is not None and size is not None and size > act["out"]:
                touch("output")
            if size is not None:
                act["out"] = size
            if self._gate_alive(job):
                touch("output")  # gate output counts as activity (12.2)
            cpu = None
            if job.get("state") == "running" and cpus is not None:
                cpu = cpus.get(job.get("pid"), 0.0)
            if cpu is not None:
                if act["cpu"] is not None and cpu - act["cpu"] >= CPU_GROWTH_MIN:
                    touch("cpu")
                act["cpu"] = act["cpu_s"] = cpu
            if act["scan_at"] is None or now_s - act["scan_at"] >= SCAN_INTERVAL:
                act["scan_at"] = now_s  # claimed: a concurrent report will not scan too
                scan_due = True
            result = dict(act)
        if not scan_due:
            return result
        try:
            newest, _count, capped = scan_worktree(job.get("cwd") or "", self.scan_cap)
        except Exception:
            newest, capped = None, True
        with self.activity_lock:
            act = self.activity.get(job_id)
            if act is None:
                return result
            if not capped and newest is not None:
                if act["mtime"] is not None and newest > act["mtime"]:
                    act["last"], act["src"] = now_s, "files"
                act["mtime"] = max(newest, act["mtime"] or 0)
            return dict(act)

    def jobs_report(self):
        """The "jobs" list of /health: running jobs and jobs whose gate still runs, at most JOBS_REPORT_MAX."""
        now_s = self.clock()
        active = [(job, self._gate_alive(job)) for job in
                  sorted(list(self.jobs.values()), key=lambda item: item.get("started_at") or "")]
        active = [(job, gate) for job, gate in active if job.get("state") == "running" or gate]
        cpus = None
        if any(job.get("state") == "running" for job, _gate in active):
            try:
                cpus = self.cpu_probe()  # one `ps` for all jobs
            except Exception:
                cpus = None
        entries = []
        for job, gate in active:  # every active job keeps its record, even beyond the reported 32
            act = self._activity_of(job, now_s, cpus)
            if len(entries) < JOBS_REPORT_MAX:
                cpu = act["cpu_s"]
                entry = {"id": job["id"], "state": job.get("state"), "alive": self._alive(job),
                         "gate_alive": gate, "idle_s": max(0, int(now_s - act["last"])),
                         "activity_src": act["src"], "cpu_s": None if cpu is None else round(cpu, 1)}
                if isinstance(job.get("tool_heartbeat"), dict):
                    entry["tool_heartbeat"] = job["tool_heartbeat"]
                entries.append(entry)
        keep = {job["id"] for job, _gate in active}
        with self.activity_lock:  # forget finished jobs
            for job_id in [key for key in self.activity if key not in keep]:
                del self.activity[job_id]
        return entries

    def get(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if not job:
                raise HttpError(404, "job not found")
            return job

    def list_public(self):
        with self.lock:
            return [self.public(job) for job in sorted(self.jobs.values(), key=lambda item: item["started_at"])]

    # ---- paid-model budget (docs/SPEC-paid-budget.md): usage, effort, review limits, profiles ----

    def cli_help(self, agent):
        """The agent CLI's help text (cached per binary), so only flags the installed CLI has are used."""
        path = self.agents.get(agent)
        if not path:
            return ""
        try:
            stamp = os.path.getmtime(path)
        except OSError:
            stamp = None
        cache = self.__dict__.setdefault("_help_cache", {})
        key = (path, stamp)
        if key not in cache:
            argv = ([path, "exec", "--help"] if agent == "codex"
                    else [path, "run", "--help"] if agent == "opencode" else [path, "--help"])
            try:
                done = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=15,
                                      stdin=subprocess.DEVNULL, env=dict(os.environ, PATH=agent_search_path()))
                cache[key] = (done.stdout or "") + (done.stderr or "")
            except (OSError, subprocess.SubprocessError):
                cache[key] = ""
        return cache[key]

    def _has_flag(self, agent, flag):
        return bool(re.search(r"(?<![\w-])" + re.escape(flag) + r"(?![\w-])", self.cli_help(agent) or ""))

    @staticmethod
    def _review_tools(job):
        """The review tool list, narrowed by the policy's claude_allow when it has one."""
        tools = [str(item) for item in (job.get("tools") or [])
                 if str(item).split("(", 1)[0] in REVIEW_READ_TOOLS]
        permitted = ((job.get("policy") or {}).get("tools") or {}).get("claude_allow")
        return [item for item in tools if item in permitted] if permitted is not None else tools

    def limits_applied(self, job):
        """What this run really passes to the CLI: null where the CLI has no such option (nothing is faked)."""
        agent = job.get("agent")
        effort = job.get("effort")
        if agent == "codex":
            return {"effort": effort, "max_turns": None, "tools": None}
        if agent != "claude":
            return {"effort": None, "max_turns": None, "tools": None}
        return {"effort": effort if effort and self._has_flag("claude", "--effort") else None,
                "max_turns": (job.get("max_turns") if job.get("max_turns") and self._has_flag("claude", "--max-turns")
                              else None),
                "tools": (self._review_tools(job) if job.get("tools") is not None and self._has_flag("claude", "--tools")
                          else None)}

    @staticmethod
    def codex_profile_dir():
        return Path(os.path.expanduser(os.environ.get("FLEET_CODEX_PROFILE") or "~/.codex-fleet"))

    def codex_profile_ready(self):
        # Ready once the owner signed it in (CODEX_HOME=~/.codex-fleet codex login). The file is never read here.
        home = self.codex_profile_dir()
        return home.is_dir() and (home / "auth.json").exists()

    @classmethod
    def _profiles_from(cls, value):
        """The `profiles` block of runner.json: {agent: [{id, dir, label}]}, or None when there is none.
        Entries with a bad id or label, or a directory outside the user's home, are left out."""
        if not isinstance(value, dict):
            return None
        home = str(Path.home())
        out = {}
        for agent in ("claude", "codex"):
            entries = value.get(agent)
            if not isinstance(entries, list):
                continue
            kept = []
            for entry in entries:
                if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                    continue
                if not PROFILE_ID.fullmatch(entry["id"]) or any(e["id"] == entry["id"] for e in kept):
                    continue
                label = entry.get("label")
                if label is not None and (not isinstance(label, str) or not PROFILE_LABEL.fullmatch(label)):
                    continue
                folder = entry.get("dir")
                if folder is not None:
                    if not isinstance(folder, str) or not (folder.startswith("~/") or os.path.isabs(folder)):
                        continue
                    folder = os.path.expanduser(folder)
                    if not cls._within(folder, home) or cls._comparable(folder) == cls._comparable(home):
                        continue
                elif entry["id"] != "fleet":
                    continue  # only the inherited profile may name no directory
                kept.append({"id": entry["id"], "dir": folder, "label": label})
            out[agent] = kept
        return out

    def profile_entries(self, agent):
        """This agent's profiles. With no `profiles` block: one, `fleet` (the inherited environment)."""
        if self.profile_config is None or agent not in self.profile_config:
            return [{"id": "fleet", "dir": None, "label": None}]
        return self.profile_config[agent]

    def profile_entry(self, agent, profile_id):
        for entry in self.profile_entries(agent):
            if entry["id"] == profile_id:
                return entry
        return None

    @staticmethod
    def profile_ready(entry):
        # Ready only means the directory exists; nothing in it is read. "fleet" is the inherited environment,
        # which doesn't use the listed directory, so it is always ready.
        return entry["id"] == "fleet" or entry["dir"] is None or os.path.isdir(entry["dir"])

    def profile_report(self):
        """For /health: per agent [{id, label, ready}]. No directories, no account identity."""
        return {agent: [{"id": e["id"], "label": e["label"], "ready": self.profile_ready(e)}
                        for e in self.profile_entries(agent)] for agent in ("claude", "codex")}

    def agent_env(self, agent, base, profile=None):
        return no_push_env(self._agent_env(agent, base, profile))

    def _agent_env(self, agent, base, profile=None):
        env = dict(base)
        if agent == "opencode":  # it reads its own auth store; no key travels in the environment (A7)
            for name in list(env):
                if (re.search(r"(_API_KEY|_TOKEN|_SECRET)$", name, re.IGNORECASE) or name in OPENCODE_ENV_DROP
                        or name.upper().startswith("OPENCODE_CONFIG")):
                    env.pop(name, None)
            # Inline config is read after the project's opencode.json (source order in `opencode debug config`;
            # last match wins is UNVERIFIED but is how its own `* deny` then specific `allow` rules read), so the
            # fleet policy decides, not the target repo.
            env["OPENCODE_CONFIG_CONTENT"] = json.dumps(OPENCODE_POLICY)
            return env
        entry = self.profile_entry(agent, profile) if profile and profile != "fleet" else None
        if entry and entry["dir"]:
            # A named profile: its directory from this runner's own config (the request only carries the id).
            env["CLAUDE_CONFIG_DIR" if agent == "claude" else "CODEX_HOME"] = entry["dir"]
            return env
        # "fleet" (or no profile): the inherited environment, exactly as before.
        if agent == "codex" and self.codex_profile_ready():
            env["CODEX_HOME"] = str(self.codex_profile_dir())
        return env

    def profiles(self, env=None):
        env = os.environ if env is None else env
        claude_dir = env.get("CLAUDE_CONFIG_DIR")
        return {"codex_profile": "fleet" if self.codex_profile_ready() else "shared",
                "claude_profile": "fleet" if claude_dir and os.path.isdir(os.path.expanduser(claude_dir)) else "shared"}

    def profile_of(self, agent):
        """The profile a job of this agent runs under (docs/SPEC-limit-handoff.md 3.1): fleet or shared."""
        return self.profiles().get(agent + "_profile") if agent in ("claude", "codex") else None

    @staticmethod
    def budget_support():
        return True

    @staticmethod
    def supported_kinds():
        return list(SUPPORTED_KINDS)

    def codex_home(self):
        return Path(os.path.expanduser(str(self.codex_profile_dir()) if self.codex_profile_ready()
                                       else os.environ.get("CODEX_HOME") or str(Path.home() / ".codex")))

    def codex_rate_limits_cached(self, max_age=15.0):
        """For /health and heartbeats, which run every few seconds: the log directories are scanned at most every
        `max_age` seconds."""
        cached = getattr(self, "_rate_limits_cache", None)
        if cached and time.time() - cached[0] < max_age:
            return cached[1]
        value = self.codex_rate_limits_report()
        self._rate_limits_cache = (time.time(), value)
        return value

    def codex_rate_limits_report(self):
        """For /health: one record per Codex profile that has one, each tagged with its profile id (a profile is an
        account: its limits are its own), [{profile, primary, secondary, seen_at}]. Empty when there are none."""
        out = []
        for entry in self.profile_entries("codex"):
            if entry["dir"]:
                home = Path(os.path.expanduser(entry["dir"]))
            else:
                home = self.codex_home()
            found = self.codex_rate_limits(home)
            if found:
                out.append({"profile": entry["id"], **found})
        return out

    @staticmethod
    def _recent_rollouts(sessions, wanted=5, max_days=7):
        """The newest rollout logs: sessions/YYYY/MM/DD/rollout-*.jsonl, newest date directories first, so a long
        history is never walked."""
        def subdirs(path):
            try:
                return sorted((p for p in path.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)
            except OSError:
                return []

        files, days = [], 0
        for year in subdirs(sessions):
            for month in subdirs(year):
                for day in subdirs(month):
                    days += 1
                    files += list(day.glob("rollout-*.jsonl"))
                    if len(files) >= wanted or days >= max_days:
                        return files
        return files + list(sessions.glob("rollout-*.jsonl"))

    def codex_rate_limits(self, home=None):
        """The newest `rate_limits` record in a Codex home's session logs (sessions/**/rollout-*.jsonl): `primary`
        is the 5-hour window, `secondary` the weekly one, each {used_percent, resets_at, window_minutes}; `seen_at`
        is the record's own timestamp (the log's modification time if it has none). The same data `codex /status`
        shows. None when there is none. Read only; only the numbers are kept, never a line of the log."""
        home = self.codex_home() if home is None else home

        def window(value):
            if not isinstance(value, dict):
                return None
            numbers = {}
            for name in ("used_percent", "resets_at", "window_minutes"):
                x = value.get(name)
                numbers[name] = x if isinstance(x, (int, float)) and not isinstance(x, bool) else None
            return numbers if numbers["used_percent"] is not None and numbers["resets_at"] is not None else None

        def stamp(event, fallback):
            text = event.get("timestamp")
            try:
                return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
            except (AttributeError, ValueError):
                return fallback

        best = None
        for path in self._recent_rollouts(home / "sessions"):
            try:
                mtime = path.stat().st_mtime
                with path.open("rb") as handle:
                    handle.seek(0, os.SEEK_END)
                    size = handle.tell()
                    handle.seek(max(0, size - 512 * 1024))  # records are appended: the end holds the newest
                    lines = handle.read().decode("utf-8", "replace").splitlines()
            except OSError:
                continue
            for line in reversed(lines):
                if '"rate_limits"' not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                payload = event.get("payload")
                limits = (payload.get("rate_limits") if isinstance(payload, dict) else None) or event.get("rate_limits")
                if not isinstance(limits, dict):
                    continue
                primary, secondary = window(limits.get("primary")), window(limits.get("secondary"))
                if primary or secondary:
                    found = {"primary": primary, "secondary": secondary, "seen_at": stamp(event, mtime)}
                    if best is None or found["seen_at"] > best["seen_at"]:
                        best = found
                    break  # the last record of this file is its newest
        return best

    @staticmethod
    def _epoch(value):
        """An epoch in seconds from a number (milliseconds when it is clearly that) or an ISO string; None otherwise."""
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return value / 1000.0 if value > 1e11 else float(value)
        try:
            return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except (AttributeError, ValueError):
            return None

    def _rate_limit_from_event(self, event):
        """One stream-json `rate_limit_event` as {windows: {"5h"|"weekly": {used_percent, resets_at}}, status,
        rejected_until}; None when it is not one or holds nothing usable. Only numbers are kept, never a line of the
        log. utilization is 0-1 (spec Part G 1), reported here as a percent."""
        info = event.get("rate_limit_info") if isinstance(event, dict) and event.get("type") == "rate_limit_event" else None
        if not isinstance(info, dict):
            return None
        windows = {}
        raw = info.get("unifiedWindows") if isinstance(info.get("unifiedWindows"), dict) else {}
        for source, name in (("five_hour", "5h"), ("seven_day", "weekly")):
            w = raw.get(source)
            used = w.get("utilization") if isinstance(w, dict) else None
            reset = self._epoch(w.get("resetsAt")) if isinstance(w, dict) else None
            if isinstance(used, (int, float)) and not isinstance(used, bool) and 0 <= used <= 1 and reset is not None:
                windows[name] = {"used_percent": round(used * 100.0, 3), "resets_at": reset}
        rejected = self._epoch(info.get("resetsAt")) if info.get("status") == "rejected" else None
        if windows or rejected:
            return {"windows": windows, "status": info.get("status"), "rejected_until": rejected}
        return None

    def claude_usage(self, max_files=60):
        """{profile: {windows, rejected_until, observed_at}}: the newest `rate_limit_event` per Claude profile.
        The event has no timestamp, so the runner stamps `observed_at` when it reads the event line live from the
        stream (`_watch_stream`) and keeps it in the job's meta (`rate_limit`); the log's mtime is never used (it made
        an old event look fresh, Part G review). Only an account with a recent job has data; an idle one goes stale on
        the controller (Part G 3a)."""
        files = []
        try:
            folders = list(self.jobs_dir.iterdir())
        except OSError:
            return {}
        for folder in folders:
            try:
                files.append(((folder / "state.json").stat().st_mtime, folder))
            except OSError:
                continue
        files.sort(key=lambda item: item[0], reverse=True)
        newest = {}
        for _mtime, folder in files[:max_files]:
            state = read_json(folder / "state.json", {})
            if not isinstance(state, dict) or state.get("agent") != "claude":
                continue
            found = state.get("rate_limit")
            at = found.get("observed_at") if isinstance(found, dict) else None
            if not isinstance(at, (int, float)) or isinstance(at, bool):
                continue  # no live observation recorded for this job
            profile = state.get("profile") if isinstance(state.get("profile"), str) and state.get("profile") else "fleet"
            if profile not in newest or at > newest[profile]["observed_at"]:
                newest[profile] = {"windows": found.get("windows") or {}, "status": found.get("status"),
                                   "rejected_until": found.get("rejected_until"), "observed_at": at}
        return newest

    def capacity_report(self):
        """For /health and heartbeats (Part G 1): per account this runner serves, [{agent, profile, slots_free,
        usage: [{window, used_percent, resets_at, source, age_s}], rejected_until}]. `age_s` is on this runner's
        clock so skew never matters; the controller turns it into its own `observed_at`."""
        at = time.time()
        running = sum(1 for job in list(self.jobs.values()) if job.get("state") == "running")
        free = max(0, int(self.max_jobs) - running)
        claude = self.claude_usage()
        try:
            codex = {item["profile"]: item for item in (self.codex_rate_limits_report() or [])}
        except Exception:
            codex = {}
        out = []
        for agent in ("claude", "codex"):
            for entry in self.profile_entries(agent):
                usage, rejected = [], None
                if agent == "claude" and entry["id"] in claude:
                    found = claude[entry["id"]]
                    rejected = found.get("rejected_until")
                    for name, w in found["windows"].items():
                        usage.append({"window": name, "used_percent": w["used_percent"], "resets_at": w["resets_at"],
                                      "source": "stream-json", "age_s": max(0.0, at - found["observed_at"])})
                elif agent == "codex" and entry["id"] in codex:
                    found = codex[entry["id"]]
                    for source, name in (("primary", "5h"), ("secondary", "weekly")):
                        w = found.get(source)
                        if isinstance(w, dict) and w.get("used_percent") is not None and w.get("resets_at") is not None:
                            usage.append({"window": name, "used_percent": w["used_percent"],
                                          "resets_at": w["resets_at"], "source": "rollout",
                                          "age_s": max(0.0, at - (found.get("seen_at") or at))})
                out.append({"agent": agent, "profile": entry["id"], "slots_free": free, "usage": usage,
                            "rejected_until": rejected})
        return out

    def capacity_cached(self, max_age=15.0):
        """For /health and heartbeats, which run every few seconds: the job logs are scanned at most every `max_age`."""
        cached = getattr(self, "_capacity_cache", None)
        if cached and time.time() - cached[0] < max_age:
            return cached[1]
        value = self.capacity_report()
        self._capacity_cache = (time.time(), value)
        return value

    def default_models(self):
        """The model each agent CLI uses when a task names none (from its settings), when one is configured."""
        found = {}
        claude_dir = os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude")
        settings = read_json(Path(os.path.expanduser(claude_dir)) / "settings.json", {})
        if isinstance(settings, dict) and isinstance(settings.get("model"), str) and settings["model"]:
            found["claude"] = settings["model"]
        codex_home = self.codex_home()
        try:
            text = (codex_home / "config.toml").read_text(encoding="utf-8")
            match = re.search(r'^model\s*=\s*"([^"\n]+)"', text, re.MULTILINE)
            if match:
                found["codex"] = match.group(1)
        except (OSError, UnicodeDecodeError):
            pass
        return found

    @staticmethod
    def _add(total, value):
        if isinstance(value, int) and not isinstance(value, bool):
            return (total or 0) + value
        return total

    def _usage(self, job, lines):
        """Tokens for the current run only. Claude: the stream-json result event; Codex: turn.completed events,
        summed. `input` counts uncached input for both (Codex reports cached tokens inside input_tokens)."""
        usage = {"input": None, "output": None, "cached": None, "cost_usd": None, "model": None}
        turns = None
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "result":
                if isinstance(event.get("num_turns"), int) and not isinstance(event.get("num_turns"), bool):
                    turns = event["num_turns"]
                found = event.get("usage")
                if isinstance(found, dict):
                    usage["input"] = self._add(self._add(None, found.get("input_tokens")),
                                               found.get("cache_creation_input_tokens"))
                    usage["output"] = self._add(None, found.get("output_tokens"))
                    usage["cached"] = self._add(None, found.get("cache_read_input_tokens"))
                    cost = event.get("total_cost_usd")
                    usage["cost_usd"] = (float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool)
                                         else None)
                    models = event.get("modelUsage")
                    if isinstance(models, dict) and models:
                        def output_tokens(name):
                            value = models[name].get("outputTokens") if isinstance(models[name], dict) else None
                            return value if isinstance(value, (int, float)) else 0
                        usage["model"] = max(models, key=output_tokens)
            elif kind == "step_finish" and job.get("agent") == "opencode":
                # Summed over every step; fields OpenCode doesn't report stay null (docs/SPEC-opencode-builder.md A5).
                part = event.get("part") if isinstance(event.get("part"), dict) else {}
                tokens = part.get("tokens") if isinstance(part.get("tokens"), dict) else {}
                cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
                usage["input"] = self._add(usage["input"], tokens.get("input"))
                usage["output"] = self._add(self._add(usage["output"], tokens.get("output")), tokens.get("reasoning"))
                usage["cached"] = self._add(usage["cached"], cache.get("read"))
                cost = part.get("cost")
                if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                    usage["cost_usd"] = (usage["cost_usd"] or 0.0) + float(cost)
                turns = (turns or 0) + 1
                usage["model"] = job.get("model")
            elif kind == "turn.completed" and isinstance(event.get("usage"), dict):
                found = event["usage"]
                given, cached = found.get("input_tokens"), found.get("cached_input_tokens")
                if isinstance(given, int) and isinstance(cached, int):
                    given = given - cached
                usage["input"] = self._add(usage["input"], given)
                usage["cached"] = self._add(usage["cached"], cached)
                usage["output"] = self._add(usage["output"], found.get("output_tokens"))
                usage["model"] = job.get("model")
        if job.get("agent") == "claude":
            transcript = self._claude_transcript_usage(job)
            if transcript is not None:
                for field in ("input", "output", "cached"):
                    if transcript[field] is not None:
                        usage[field] = max(usage[field], transcript[field]) if usage[field] is not None else transcript[field]
                if usage["cost_usd"] is not None:
                    usage["cost_source"] = "result"
                elif transcript["cost_usd"] is not None:
                    usage["cost_usd"] = transcript["cost_usd"]
                    usage["cost_source"] = "transcript"
                if usage["model"] is None:
                    usage["model"] = transcript["model"]
            elif usage["cost_usd"] is not None:
                usage["cost_source"] = "result"
        if job.get("agent") == "opencode" and usage["cost_usd"] is not None:
            # The cap is per task, not per launch: report the task's running total (what the controller's delta
            # bookkeeping expects of a session total) and keep it for the next resume's check.
            usage["cost_usd"] += job.get("cost_prior") or 0.0
            job["cost_total"] = usage["cost_usd"]
        return usage, turns

    @staticmethod
    def _claude_price(model):
        """List prices per million tokens: input, output, cache read, cache write."""
        prices = {
            "opus": (5, 25, 0.5, 6.25),
            "sonnet": (3, 15, 0.3, 3.75),
            "haiku": (1, 5, 0.1, 1.25),
            "fable": (15, 75, 1.5, 18.75),
        }
        model = model.lower() if isinstance(model, str) else ""
        for name, price in prices.items():
            if name in model:
                return price
        return None

    def _claude_transcript_usage(self, job):
        """Return this Claude run's de-duplicated assistant usage from its session transcript."""
        session_id = job.get("session_id")
        started = started_epoch(job)
        cwd = job.get("cwd")
        if not isinstance(session_id, str) or not session_id or started is None or not isinstance(cwd, str):
            return None
        config = self._agent_env("claude", os.environ, job.get("profile")).get("CLAUDE_CONFIG_DIR")
        config = config or str(Path.home() / ".claude")
        slug = re.sub(r"[^A-Za-z0-9]", "-", cwd)
        path = Path(os.path.expanduser(config)) / "projects" / slug / (session_id + ".jsonl")
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return None
        totals = {"input": 0, "output": 0, "cached": 0, "cache_creation": 0}
        messages = {}
        for line in lines:
            try:
                event = json.loads(line)
                stamp = event.get("timestamp") if isinstance(event, dict) else None
                parsed = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00")) if isinstance(stamp, str) else None
                if parsed is not None and parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=datetime.timezone.utc)
                when = parsed.timestamp() if parsed is not None else None
            except (OverflowError, ValueError, TypeError):
                continue
            if when is None or when < started or event.get("type") != "assistant":
                continue
            message = event.get("message")
            if not isinstance(message, dict) or not isinstance(message.get("id"), str):
                continue
            values = message.get("usage")
            values = values if isinstance(values, dict) else {}
            numbers = tuple(value if isinstance(value, int) and not isinstance(value, bool) else 0
                            for value in (values.get("input_tokens"), values.get("output_tokens"),
                                          values.get("cache_read_input_tokens"), values.get("cache_creation_input_tokens")))
            model = message.get("model")
            previous = messages.get(message["id"])
            if previous is None:
                messages[message["id"]] = {"numbers": numbers, "model": model}
            else:
                merged = tuple(max(old, new) for old, new in zip(previous["numbers"], numbers))
                messages[message["id"]] = {"numbers": merged,
                                             "model": model if numbers[1] >= previous["numbers"][1] else previous["model"]}
        if not messages:
            return None
        models = {}
        for message in messages.values():
            numbers = message["numbers"]
            totals["input"] += numbers[0] + numbers[3]
            totals["output"] += numbers[1]
            totals["cached"] += numbers[2]
            totals["cache_creation"] += numbers[3]
            if isinstance(message["model"], str):
                models[message["model"]] = models.get(message["model"], 0) + numbers[1]
        model = max(models, key=models.get) if models else None
        price = self._claude_price(model)
        cost = None if price is None else ((totals["input"] - totals["cache_creation"]) * price[0] +
                                           totals["output"] * price[1] + totals["cached"] * price[2] +
                                           totals["cache_creation"] * price[3]) / 1_000_000
        return {key: totals[key] for key in ("input", "output", "cached")} | {"cost_usd": cost, "model": model}

    @staticmethod
    def _opencode_error(job, lines):
        """`opencode_<auth|credit|provider_error|cost_cap>: <tail>` for a failed run, else None. The reason is read
        from stderr lines and `error` events of this run; a cost-cap stop sets it itself."""
        if job.get("agent") != "opencode":
            return None
        if job.get("config_refused"):
            return job["config_refused"]
        if job.get("cost_cap_hit"):
            return "opencode_cost_cap: run stopped, cost passed $%s" % job.get("max_cost_usd")
        if job.get("wrote_files"):
            return "opencode_wrote_files: a read-only opencode task must not change files: " + ", ".join(job["wrote_files"][:10])
        if job.get("exit_code") in (0, None):
            return None
        texts = []
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                if line.strip():
                    texts.append(line.strip())
                continue
            if isinstance(event, dict) and event.get("type") == "error":
                found = event.get("error", event.get("message"))
                if isinstance(found, dict):
                    found = found.get("message") or found.get("data") or json.dumps(found)
                if isinstance(found, str) and found.strip():
                    texts.append(found.strip())
        tail = " | ".join(texts)[-600:]
        detail = error_line(tail) if tail else "exit %s" % job.get("exit_code")
        return "opencode_%s: %s" % (opencode_failure(tail), detail)

    @staticmethod
    def _codex_error(job, lines):
        """The last error Codex reported in this run: an `error:` line on its stderr (events.jsonl holds both
        streams) or the message of an `error` or `turn.failed` event. Only for a failed run; redacted and trimmed.
        A usage-limit message ("... try again at 1:00 PM") reaches the controller this way."""
        if job.get("agent") != "codex" or job.get("exit_code") in (0, None):
            return None
        found = None
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                if ERROR_LINE.match(line):
                    found = re.sub(r"^\s*error\b\s*[:\-]\s*", "error: ", line, count=1, flags=re.IGNORECASE)
                continue
            if not isinstance(event, dict):
                continue
            message = None
            if event.get("type") == "error":
                message = event.get("message")
            elif event.get("type") == "turn.failed":
                failure = event.get("error")
                message = failure.get("message") if isinstance(failure, dict) else failure
            if isinstance(message, str) and message.strip():
                found = message
        return error_line(found) if found else None

    def _parse_events(self, job):
        raw_path = self._job_dir(job) / "events.jsonl"
        session_id = None
        result = ""
        denials = []
        try:
            with open(raw_path, "rb") as handle:
                data = handle.read()
        except OSError:
            return
        offset = job.get("events_offset") or 0
        if not isinstance(offset, int) or not 0 <= offset <= len(data):
            offset = 0
        lines = data.decode("utf-8", errors="replace").split("\n")
        current = data[offset:].decode("utf-8", errors="replace").split("\n")
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") in ("system", "result") and event.get("session_id"):
                session_id = event["session_id"]
            if event.get("type") == "thread.started" and event.get("thread_id"):
                session_id = event["thread_id"]
            if job.get("agent") == "opencode" and isinstance(event.get("sessionID"), str):
                session_id = event["sessionID"]
        job["session_id"] = session_id or job.get("session_id")
        job["usage"], job["num_turns"] = self._usage(job, current)
        job["error"] = self._codex_error(job, current) or self._opencode_error(job, current)
        job["max_turns_hit"] = self._hit_max_turns(current)
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):  # stderr lines such as `null` or `7` are valid JSON but not events
                continue
            event_type = event.get("type")
            if event_type in ("system", "result") and event.get("session_id"):
                session_id = event["session_id"]
            if event_type == "thread.started" and event.get("thread_id"):
                session_id = event["thread_id"]
            if event_type == "result":
                if isinstance(event.get("result"), str):
                    result = event["result"]
                found = event.get("permission_denials")
                denials = [
                    {"tool": item.get("tool_name") or item.get("tool") or "",
                     "input": item.get("tool_input", item.get("input"))}
                    for item in (found if isinstance(found, list) else []) if isinstance(item, dict)
                ]
            if event_type in ("item.completed", "item.updated"):
                item = event.get("item")
                item = item if isinstance(item, dict) else {}
                if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                    result = item["text"]
            if event_type == "text" and job.get("agent") == "opencode":
                part = event.get("part") if isinstance(event.get("part"), dict) else {}
                if isinstance(part.get("text"), str) and part["text"].strip():
                    result = part["text"]
            if event_type == "ollama.result":
                result = event.get("text") or ""
        job["session_id"] = session_id or job.get("session_id")
        if job.get("agent") == "opencode" and job.get("kind") == "map" and result.strip():
            fd = os.open(self._job_dir(job) / "map.md", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(result)  # the whole text; `result` below is trimmed
        job["result"] = trim(result or job.get("result", ""))
        job["denials"] = denials

    def _parse_events_safe(self, job):
        """Parsing events must never keep a job from being settled (t-253101a7)."""
        try:
            self._parse_events(job)
        except Exception as exc:
            self.audit("parse_failed", "%s: %s" % (job.get("id"), error_line(exc)))

    def _deadline(self, job):
        minutes = min(self.max_job_minutes, job.get("timeout_minutes", self.max_job_minutes))
        return (started_epoch(job) or time.time()) + minutes * 60

    def refresh(self, job):
        checkpoint = None
        with self.lock:
            if job.get("state") != "running" or job.get("capping"):
                return  # a capped job is being stopped and resumed by its monitor (_cap_stop)
            exit_path = self._job_dir(job) / job.get("exit_file", "exit_code")
            exit_code = None
            try:
                exit_code = int(exit_path.read_text(encoding="ascii").strip())
            except (OSError, ValueError):
                pass
            if exit_code is None:
                if not process_alive(job.get("pid")):
                    job["state"] = "lost"
                    job["ended_at"] = now()
                    self._reap_group(job)  # the leader is gone; children may not be (12.9)
                    self._parse_events_safe(job)
                    self._save(job)
                elif time.time() >= self._deadline(job):
                    # The monitor thread normally does this; if it is gone (crashed, or not restarted), a poll must.
                    self._timeout(job)
                return
            # Parse first: the state must change once, so a poll never sees `exited` for a run that is `capped`.
            if job.get("agent") == "opencode":
                job["exit_code"] = exit_code  # its failure reason is read from the stream and needs the exit code
                if self._opencode_over_cap(job):
                    # A fast run can end between two cost checks: settle it as cost_cap all the same (A16).
                    job["cost_cap_hit"] = True
                    exit_code = exit_code or 125
                    job["exit_code"] = exit_code
            if job.get("agent") == "opencode" and job.get("kind") in ("map", "audit"):
                changed = self._map_changes(job)
                if changed:  # M5: a map that touched the worktree fails, whatever its exit code
                    job["wrote_files"] = changed
                    exit_code = exit_code or 1
                    job["exit_code"] = exit_code
            self._parse_events_safe(job)
            job["exit_code"] = exit_code
            job["ended_at"] = now()
            if job.pop("max_turns_hit", False):
                # The CLI's own --max-turns ended the run: a cap, not a failure (spec Part H 3.2).
                checkpoint = ("capped", {"reason": "max_turns", "limit": job.get("max_turns"),
                                           "turns": job.get("num_turns"), "stop": "cli"})
                job["capping"] = True
            else:
                if self._usage_limit_hit(job):
                    checkpoint = ("usage", None)
                    job["capping"] = True
                else:
                    job["state"] = "exited"
            self._save(job)
            if checkpoint is not None:
                pass
            elif job["state"] == "capped":
                return
            elif exit_code == 0 and job.get("gate"):
                self._start_gate(job)
            elif job.get("gate"):
                job["gate"]["state"] = "skipped"
                self._save(job)
        if checkpoint is None:
            return
        kind, cap = checkpoint
        summary = self._last_assistant_text(job, prefer_verdict=cap and cap.get("reason") == "loop")
        self._wip_checkpoint(job, "capped (%s)" % cap.get("reason", "unknown") if cap else "usage limit", summary)
        with self.lock:
            job.pop("capping", None)
            if cap:
                self._mark_capped(job, cap, summary)
            else:
                job["state"] = "exited"
            self._save(job)

    @staticmethod
    def _hit_max_turns(lines):
        """True when the run's own `result` event ended it with subtype error_max_turns (the CLI's --max-turns)."""
        for text in lines:
            if '"error_max_turns"' not in text:
                continue
            try:
                event = json.loads(text)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("type") == "result" and event.get("subtype") == "error_max_turns":
                return True
        return False

    def _mark_capped(self, job, cap, summary=None):
        """Settle a job as `capped` (Part H 3.2): not a failure. The handoff summary (the model's last text) is saved
        to handoff.md in the job dir and becomes the job result. The worktree is left as it is, so uncommitted work
        stays for the next session."""
        loop = cap.get("reason") == "loop"
        summary = summary if summary is not None else self._last_assistant_text(job, prefer_verdict=loop)
        if summary:
            words = summary.split()
            if len(words) > 300 and not loop and job.get("kind") not in REVIEW_KINDS:
                # a loop cut keeps the full text (it may hold a review verdict); so does a review's report
                summary = " ".join(words[:300])
            try:
                (self._job_dir(job) / "handoff.md").write_text(summary + "\n", encoding="utf-8")
            except OSError:
                pass
        job.update({"state": "capped", "cap": cap, "ended_at": job.get("ended_at") or now(),
                    "result": trim(summary or job.get("result") or "capped before any summary was written")})
        if job.get("gate"):
            job["gate"]["state"] = "skipped"

    @staticmethod
    def _usage_limit_hit(job):
        """Whether this failed run ended because its provider quota was exhausted."""
        if job.get("exit_code") == 0:
            return False
        if re.search(r"\b(?:usage|rate)[ _-]*limit\b", str(job.get("error") or ""), re.IGNORECASE):
            return True
        return bool((job.get("rate_limit") or {}).get("rejected_until"))

    def _wip_checkpoint(self, job, reason, summary=""):
        """Commit a capped/limited worktree and durable handoff note before it settles.

        This is intentionally local-only: it uses the same disabled hooks and signing
        behaviour as the explicit checkpoint endpoint, and never pushes.
        """
        try:
            self._settle_group(job)  # may wait; callers invoke this outside self.lock
            message_tail = (summary or self._last_assistant_text(job) or job.get("result") or "").strip()[-2000:]
            result = self._checkpoint_worktree(job, "WIP checkpoint: " + str(reason), message_tail,
                                                allow_running=True)
            if result["committed"]:
                self.audit("wip_checkpoint", "job %s checkpointed: %s (%d paths left out)" %
                           (job["id"], reason, len(result["excluded"])))
        except HttpError as exc:
            self.audit("wip_checkpoint_failed", "%s: %s" % (job.get("id"), error_line(exc.detail)))
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            self.audit("wip_checkpoint_failed", "%s: %s" % (job.get("id"), error_line(exc)))

    def _last_assistant_text(self, job, prefer_verdict=False):
        """The text of the last assistant message with text in this run's stream; "" when there is none. With
        `prefer_verdict` (a loop cut), the last text that parses as a review verdict wins over a later one."""
        try:
            data = (self._job_dir(job) / "events.jsonl").read_bytes()
        except OSError:
            return ""
        offset = job.get("events_offset") or 0
        found = ""
        verdict = ""
        for line in data[offset if isinstance(offset, int) and 0 <= offset <= len(data) else 0:].decode(
                "utf-8", "replace").split("\n"):
            if '"assistant"' not in line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            message = event.get("message") if isinstance(event, dict) and event.get("type") == "assistant" else None
            content = message.get("content") if isinstance(message, dict) else None
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str) \
                        and block["text"].strip():
                    found = block["text"].strip()
                    if prefer_verdict and '"verdict"' in found:
                        try:
                            parsed = json.loads(found)
                        except ValueError:
                            parsed = None
                        if isinstance(parsed, dict) and "verdict" in parsed:
                            verdict = found
        return verdict or found

    def _watch_stream(self, job, st):
        """Read the new lines of events.jsonl as the job writes them (Part H 3.2; Part G review MED). Counts assistant
        turns by unique message.id, tracks the context size of the last turn, and stamps `rate_limit.observed_at`
        with the time the event line was read here, never the file's mtime. Returns the cap hit, or None."""
        try:
            with open(self._job_dir(job) / "events.jsonl", "rb") as handle:
                handle.seek(st["pos"])
                chunk = handle.read()
        except OSError:
            return None
        if not chunk:
            return None
        st["pos"] += len(chunk)
        data = st["buf"] + chunk
        start = st["pos"] - len(data)  # file offset of data[0]
        *lines, st["buf"] = data.split(b"\n")
        caps = st["caps"]
        end = start
        for raw in lines:
            end += len(raw) + 1  # file offset just after this line
            if (b'"assistant"' not in raw and b'"rate_limit_event"' not in raw and b'"user"' not in raw
                    and b'"result"' not in raw
                    and b'"item.started"' not in raw and b'"item.updated"' not in raw
                    and b'"item.completed"' not in raw):
                continue
            try:
                event = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            kind = event.get("type") if isinstance(event, dict) else None
            if kind == "rate_limit_event":
                found = self._rate_limit_from_event(event)
                if found and end > st["stamp_from"]:  # a restored monitor's catch-up lines are old: never stamped
                    job["rate_limit"] = {**found, "observed_at": time.time()}
                    st["dirty"] = True
            elif kind == "assistant":
                message = event.get("message") if isinstance(event.get("message"), dict) else {}
                if job.get("agent") == "claude":
                    st.setdefault("loop", LoopDetector()).assistant(message)
                mid = message.get("id")
                if isinstance(mid, str) and mid not in st["ids"]:
                    st["ids"].add(mid)
                    job["turns_seen"] = len(st["ids"])
                for block in message.get("content") if isinstance(message.get("content"), list) else []:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text" and isinstance(block.get("text"), str) and block["text"].strip():
                        self._silent_tool_text(job, st)
                    elif block.get("type") == "tool_use":
                        if isinstance(block.get("id"), str):
                            st["pending"].add(block["id"])
                            st.setdefault("tool_inputs", {})[block["id"]] = (block.get("name"), block.get("input"))
                        self._silent_tool_call(job, st, block.get("name"), block.get("input"))
                usage = message.get("usage") if isinstance(message.get("usage"), dict) else {}
                context = sum(v for v in (usage.get("input_tokens"), usage.get("cache_read_input_tokens"),
                                          usage.get("cache_creation_input_tokens"))
                              if isinstance(v, int) and not isinstance(v, bool))
                if context:
                    job["last_context"] = context  # every run, whatever stops it (message() reads it)
                    st["dirty"] = True
                if st["cap"] is None:
                    if caps.get("turns") and len(st["ids"]) >= caps["turns"]:
                        st["cap"] = {"reason": "turns", "limit": caps["turns"], "turns": len(st["ids"])}
                    elif caps.get("context") and context >= caps["context"]:
                        st["cap"] = {"reason": "context", "limit": caps["context"], "context": context,
                                     "turns": len(st["ids"])}
            elif kind == "user":
                message = event.get("message") if isinstance(event.get("message"), dict) else {}
                for block in message.get("content") if isinstance(message.get("content"), list) else []:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        st["pending"].discard(block.get("tool_use_id"))
                        call = st.setdefault("tool_inputs", {}).pop(block.get("tool_use_id"), ("tool", None))
                        text = block.get("content")
                        text = text if isinstance(text, str) else json.dumps(text, default=str)
                        denied = bool(block.get("is_error")) and bool(_CLAUDE_POLICY_DENIAL_RE.search(text or ""))
                        if denied:
                            st["tool_result_denial_seen"] = True
                        denied_cap = self._record_tool_outcome(job, st, call[0], call[1], denied)
                        if denied_cap is not None:
                            return denied_cap
                        if job.get("agent") == "claude":
                            st.setdefault("loop", LoopDetector()).tool_result(block)
                if st["cap"] is None and st.get("loop") and st["loop"].found:
                    st["cap"] = st["loop"].found
                if st["cap"] is not None and not st["pending"]:
                    return st["cap"]  # every tool call of the turn that hit the cap has its result
            elif kind in ("item.started", "item.updated", "item.completed"):
                item = event.get("item") if isinstance(event.get("item"), dict) else {}
                if item.get("type") == "agent_message" and isinstance(item.get("text"), str) and item["text"].strip():
                    self._silent_tool_text(job, st)
                elif kind == "item.started" and item.get("type") in ("command_execution", "mcp_tool_call", "tool_call"):
                    name = item.get("name") if item.get("type") == "mcp_tool_call" else item.get("type")
                    self._silent_tool_call(job, st, name, item)
                elif kind == "item.completed" and item.get("type") in ("command_execution", "mcp_tool_call", "tool_call"):
                    denied_cap = self._record_tool_outcome(
                        job, st, item.get("name") or item.get("type"), item, item.get("status") == "declined")
                    if denied_cap is not None:
                        return denied_cap
            elif kind == "result":
                # Claude can report only a final permission_denials list; use it solely when no streamed denial was seen.
                if not st.get("tool_result_denial_seen"):
                    found = event.get("permission_denials")
                    for denial in found if isinstance(found, list) else []:
                        if isinstance(denial, dict):
                            denied_cap = self._record_tool_outcome(
                                job, st, denial.get("tool_name") or denial.get("tool"),
                                denial.get("tool_input", denial.get("input")), True)
                            if denied_cap is not None:
                                return denied_cap
            # OpenCode's JSON stream has text and step events in this runner; no policy-refusal tool event shape is
            # verified, so do not infer a refusal from ordinary tool-error text.
            if st["cap"] is None and st.get("loop") and st["loop"].found:
                st["cap"] = st["loop"].found
        if st["cap"] is not None and st["cap"].get("reason") == "loop" and not st["pending"]:
            return st["cap"]  # a text-only loop has no tool result to wait for
        return None

    @staticmethod
    def _denied_command(name, tool_input):
        if isinstance(tool_input, dict):
            command = tool_input.get("command", tool_input.get("cmd"))
        else:
            command = tool_input
        if command is None:
            command = name or "tool"
        if not isinstance(command, str):
            command = json.dumps(command, default=str)
        return redact_text(command)[:80]

    def _record_tool_outcome(self, job, st, name, tool_input, denied):
        """Track completed tool calls and return the terminal denial marker when policy blocks the run."""
        st["tool_calls"] = st.get("tool_calls", 0) + 1
        st.setdefault("denied_commands", [])
        st.setdefault("denials_in_a_row", 0)
        st.setdefault("first_five_refused", True)
        if denied:
            st["denials_in_a_row"] += 1
            if len(st["denied_commands"]) < 5:
                st["denied_commands"].append(self._denied_command(name, tool_input))
        else:
            st["denials_in_a_row"] = 0
            if st["tool_calls"] <= 5:
                st["first_five_refused"] = False
        job["denied_commands"] = list(st["denied_commands"])
        st["dirty"] = True
        if ((st["tool_calls"] == 5 and st["first_five_refused"])
                or st["denials_in_a_row"] >= 10):
            return {"reason": "tools_denied"}
        return None

    @staticmethod
    def _touched_files(cwd):
        """The current changed and untracked paths, bounded for the controller heartbeat."""
        try:
            done = subprocess.run(["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"], cwd=cwd,
                                  capture_output=True, text=True, errors="replace", timeout=5)
        except (OSError, subprocess.SubprocessError):
            return []
        if done.returncode:
            return []
        paths, skip = [], False
        for entry in done.stdout.split("\0"):
            if not entry:
                continue
            if skip:
                skip = False
                continue
            if len(entry) < 4:
                continue
            paths.append(entry[3:][:240])
            skip = entry[:2].strip() in ("R", "C")
            if len(paths) == 20:
                break
        return paths

    def _silent_tool_text(self, job, st):
        """Assistant text ends a silent sequence and withdraws its old heartbeat."""
        st["silent_tool_calls"] = 0
        st["next_silent_tool_heartbeat"] = self.silent_tool_heartbeat_calls
        if job.pop("tool_heartbeat", None) is not None:
            st["dirty"] = True

    def _silent_tool_call(self, job, st, name, _input):
        """Publish every Nth tool call made without assistant text through the existing node heartbeat."""
        count = st["silent_tool_calls"] = st.get("silent_tool_calls", 0) + 1
        threshold = st.get("next_silent_tool_heartbeat", self.silent_tool_heartbeat_calls)
        if count < threshold:
            return
        st["next_silent_tool_heartbeat"] = threshold + self.silent_tool_heartbeat_calls
        job["tool_heartbeat"] = {"last_tool": str(name or "tool")[:160],
                                 "files_touched": self._touched_files(job.get("cwd") or ""), "count": count}
        st["dirty"] = True

    def _cap_stop(self, job, cap):
        """Stop a job at its cap after the current turn and settle it `capped`. The prompt arrives on a file, so the
        running session cannot take the stop instruction: it is terminated, then its session is resumed once with
        STOP_INSTRUCTION (max 5 turns) so the work is committed and the handoff summary written (spec Part H 5: a cap
        never cuts off a commit). The job stays `running` until that run ends."""
        with self.lock:
            if job.get("state") != "running" or job.get("capping"):
                return
            job["capping"] = True  # refresh() must not call the killed process `lost`
            pid = job.get("pid")
            if self._group_ok(job):
                try:
                    self._kill_group(pid, force=False)
                except ProcessLookupError:
                    pass
                except (OSError, subprocess.SubprocessError) as exc:
                    self.audit("kill_failed", "%s: cap stop failed: %s" % (job.get("id"), error_line(exc)))
                job["group_gone"] = self._wait_group_gone(pid, 2.0)
                if not job["group_gone"]:
                    self._reap_group(job)
            else:
                self.audit("kill_skipped", "%s: pid %s is not the job's recorded group leader" % (job.get("id"), pid))
            self._parse_events_safe(job)
        stop = "terminated"
        try:
            if cap.get("reason") != "loop" and self._stop_run(job):  # a loop is cut off: no resume
                stop = "resumed"
        except Exception as exc:
            self.audit("cap_resume_failed", "%s: %s" % (job.get("id"), error_line(exc)))
        with self.lock:
            self._parse_events_safe(job)
            job.pop("max_turns_hit", None)
            job["exit_code"] = None
            summary = self._last_assistant_text(job, prefer_verdict=cap.get("reason") == "loop")
        settled_cap = {**cap, "stop": stop}
        self._wip_checkpoint(job, "capped (%s)" % settled_cap.get("reason", "unknown"), summary)
        with self.lock:
            job.pop("capping", None)
            self._mark_capped(job, settled_cap, summary)
            self._save(job)

    def _stop_run(self, job):
        """Resume the capped session once with the stop instruction. Its output is appended to events.jsonl, so the
        last assistant text (the handoff summary) is read from there. False when there is no session to resume."""
        if not job.get("session_id"):
            return False
        review = job.get("kind") in REVIEW_KINDS
        instruction, seconds, run = STOP_INSTRUCTION, CAP_STOP_SECONDS, {**job, "max_turns": 5}
        if review:
            # A review stop run writes its report with no tools (`--tools ""`), and only time bounds it. Without
            # the flag the run could not be kept from reading on, so it is not sent (spec R3).
            if job["agent"] == "claude":
                if not self._has_flag("claude", "--tools"):
                    applied = job.get("limits_applied") if isinstance(job.get("limits_applied"), dict) else {}
                    job["limits_applied"] = {**applied, "stop_run": "no_tools_flag"}
                    return False
                run["tools"] = []
            instruction, seconds = REVIEW_STOP_INSTRUCTION, CAP_STOP_SECONDS_REVIEW
        cmd = self._command(run, instruction, job.get("allowed_tools"), True)
        env = self.agent_env(job["agent"], os.environ.copy(), job.get("profile_id"))
        env["PATH"] = agent_search_path()
        if lean_profile_kind(job.get("kind")) and lean_enabled():
            env["FLEET_JOB_DIR"] = str(self._job_dir(job))
        try:
            done = subprocess.run(cmd, cwd=job["cwd"], env=env, input=instruction.encode(),
                                  capture_output=True, timeout=seconds)
            output = done.stdout
        except subprocess.TimeoutExpired as exc:
            if not review:
                raise
            output = exc.stdout or b""  # keep what the report had so far; the last assistant text is parsed from it
            self.audit("cap_stop_timeout", "%s: review stop run kept %d bytes" % (job.get("id"), len(output)))
        with open(self._job_dir(job) / "events.jsonl", "ab") as log:
            log.write(output if output.endswith(b"\n") or not output else output + b"\n")
        return True

    def _start_monitor(self, job, process=None):
        def monitor():
            deadline = self._deadline(job)
            offset = job.get("events_offset")
            watch = {"pos": offset if isinstance(offset, int) and offset >= 0 else 0, "buf": b"", "ids": set(),
                     "cap": None, "dirty": False, "pending": set(), "stamp_from": 0,
                     "tool_inputs": {}, "tool_calls": 0, "denials_in_a_row": 0, "denied_commands": [],
                     "tool_result_denial_seen": False,
                     "first_five_refused": True,
                     "caps": token_caps(job.get("kind")) if job.get("agent") == "claude" else {}}

            if process is None:  # restored after a runner restart: what is already in the log is old
                try:
                    watch["stamp_from"] = (self._job_dir(job) / "events.jsonl").stat().st_size
                except OSError:
                    pass

            def observe(allow_cap=True):
                try:
                    cap = self._watch_stream(job, watch)
                    if watch["dirty"]:
                        watch["dirty"] = False
                        with self.lock:
                            self._save(job)
                    if cap is not None and allow_cap and job.get("state") == "running":
                        if cap.get("reason") == "tools_denied":
                            self._tools_denied_stop(job, watch["denied_commands"])
                        else:
                            self._cap_stop(job, cap)
                except Exception as exc:
                    self.audit("monitor_error", "%s: watch: %s" % (job.get("id"), error_line(exc)))

            def alive():
                return process.poll() is None if process is not None else process_alive(job.get("pid"))

            # An exception must never end this thread: it is what enforces max_job_minutes (t-253101a7).
            errors = 0
            next_cost_check = 0
            while job.get("state") == "running":
                # The deadline comes first, in its own try, so a failing alive() can never hide it.
                if time.time() >= deadline:
                    try:
                        self._timeout(job)
                        if job.get("state") != "running":
                            return
                    except Exception as exc:
                        errors += 1
                        if errors == 1 or errors % 150 == 0:  # rate-limited: about every 30 s
                            self.audit("monitor_error", "%s: %s" % (job.get("id"), error_line(exc)))
                try:
                    if not alive():
                        break
                except Exception as exc:  # unknown: assume alive; refresh() still covers the deadline
                    errors += 1
                    if errors == 1 or errors % 150 == 0:
                        self.audit("monitor_error", "%s: %s" % (job.get("id"), error_line(exc)))
                observe()
                if job.get("state") != "running":
                    return
                if job.get("agent") == "opencode" and job.get("max_cost_usd") and time.time() >= next_cost_check:
                    next_cost_check = time.time() + 1
                    if self._opencode_over_cap(job):
                        self._cost_cap_stop(job)
                        if job.get("state") != "running":
                            return
                time.sleep(0.2)
            if process is not None:
                try:
                    process.wait(timeout=5)
                except (OSError, subprocess.SubprocessError):
                    pass
            observe(False)  # lines written just before the exit (a short job's rate_limit_event)
            if job.get("state") != "running":
                return
            # The wrapper writes its code immediately before exiting; allow that write to land.
            for _ in range(20):
                try:
                    self.refresh(job)
                except Exception as exc:
                    self.audit("monitor_error", "%s: %s" % (job.get("id"), error_line(exc)))
                if job.get("state") != "running":
                    break
                time.sleep(0.05)
        threading.Thread(target=monitor, name="job-" + job["id"], daemon=True).start()

    def _kill_group(self, pid, force=True):
        if not pid:
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=10)
        else:
            os.killpg(pid, signal.SIGKILL if force else signal.SIGTERM)

    def _group_ok(self, job):
        """Only a job's own process group may be signalled: the pgid it was started with must still be its pid
        (it is a session leader from start_new_session), and whatever lives at that pid now must be the process
        that was started: its start time must equal the one saved at launch. If the leader is gone, nothing
        lives there to confuse (the kernel does not reuse a pid while its group exists). If the start time can't
        be read, or the job has none saved while something lives at the pid, refuse."""
        pid = job.get("pid")
        if not (isinstance(pid, int) and pid > 1 and job.get("pgid", pid) == pid):
            return False
        live = proc_start(pid)
        if live is None:
            return False
        return live == "" or live == job.get("pid_start")

    def _old_group_alive(self, job, wait=1.5):
        """True when a stopped job's process group may still be running (resume and hand-off must wait).
        `wait` seconds are spent letting a normal exit finish: callers holding self.lock pass 0."""
        if job.get("group_gone") is True:
            return False
        if self._group_ok(job):
            # The wrapper writes the exit code just before it exits: give a normal exit a moment to finish.
            if not wait:
                return group_alive(job.get("pid"))
            return not self._wait_group_gone(job.get("pid"), wait)
        if os.name != "nt" and job.get("pid_start"):
            live = proc_start(job.get("pid"))
            if live and live != job["pid_start"]:
                return False  # the pid was reused: the job's own leader (and group) is long gone
        # Identity unverifiable: fail closed. Only a job known lost (reboot) has no group to wait for.
        return job.get("state") != "lost"

    def _settle_group(self, job):
        """Wait for a stopped job's group to exit. Call without self.lock: it sleeps up to 1.5 s."""
        # A capping job is still `running` until its checkpoint lands, but its process is over: wait for the
        # group too, or _checkpoint_guard sees it alive and the WIP commit is silently skipped.
        settling = job.get("state") != "running" or bool(job.get("capping"))
        if settling and job.get("group_gone") is not True and self._group_ok(job):
            job["group_gone"] = self._wait_group_gone(job.get("pid"), 1.5)
        elif (settling and job.get("group_gone") is None
              and job.get("pgid") == job.get("pid") and not group_alive(job.get("pid"))):
            # The recorded leader has gone and its process group is absent, so a later
            # resume need not fail closed merely because proc_start can no longer inspect it.
            job["group_gone"] = True

    def _refuse_if_group_alive(self, job):
        if self._old_group_alive(job, wait=0):
            raise HttpError(409, "the job's old process group is still alive; stop it before resuming or handing off")

    @staticmethod
    def _wait_group_gone(pgid, seconds):
        end = time.monotonic() + seconds
        while group_alive(pgid):
            if time.monotonic() >= end:
                return False
            time.sleep(0.05)
        return True

    def _signal_group(self, job, force):
        try:
            self._kill_group(job.get("pid"), force=force)
        except ProcessLookupError:
            pass  # already gone
        except (OSError, subprocess.SubprocessError) as exc:
            self.audit("kill_failed", "%s: group %s failed: %s" % (
                job.get("id"), "SIGKILL" if force else "SIGTERM", error_line(exc)))

    def _reap_group(self, job, graceful=False):
        """Stop whatever is left of the job's process group and record `group_gone` (true only when the runner
        saw the whole group disappear). Returns it. Never raises; failures are audited (12.9)."""
        gone = False
        try:
            pid = job.get("pid")
            if not self._group_ok(job):
                self.audit("kill_skipped", "%s: pid %s is not the job's recorded group leader" % (job.get("id"), pid))
            elif os.name == "nt":
                if process_alive(pid) and self._group_ok(job):
                    self._signal_group(job, True)
                gone = self._wait_group_gone(pid, 2.0)
            else:
                if graceful and group_alive(pid):
                    self._signal_group(job, False)
                    self._wait_group_gone(pid, 1.0)
                if group_alive(pid) and self._group_ok(job):  # identity again: the graceful wait took a while
                    self._signal_group(job, True)
                    self._wait_group_gone(pid, 2.0)
                gone = not group_alive(pid)
            if not gone and self._group_ok(job):
                self.audit("group_survived", "%s: process group %s is still alive" % (job.get("id"), job.get("pid")))
        except Exception as exc:
            self.audit("kill_failed", "%s: group check failed: %s" % (job.get("id"), error_line(exc)))
        job["group_gone"] = gone
        return gone

    @staticmethod
    def _git_ok(cwd, *args):
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True).returncode == 0

    @staticmethod
    def _map_snapshot(job):
        """HEAD plus every status line, ignored and untracked files included; None when git can't say."""
        status = subprocess.run(["git", "-C", job["cwd"], "status", "--porcelain", "--ignored", "--untracked-files=all"],
                                capture_output=True, text=True)
        head = subprocess.run(["git", "-C", job["cwd"], "rev-parse", "HEAD"], capture_output=True, text=True)
        if status.returncode or head.returncode:
            return None
        lines = sorted(status.stdout.splitlines())
        return {"head": head.stdout.strip(), "status": lines, "files": JobManager._map_untracked_files(job["cwd"], lines)}

    @staticmethod
    def _map_untracked_files(cwd, lines):
        """Ignored and untracked paths (directories walked, .git skipped) -> [size, mtime_ns, sha256 of files up to
        1 MB]. `git diff` skips ignored files, so an edit to one is only visible here."""
        found = {}

        def record(path):
            try:
                info = os.lstat(path)
                digest = None
                if stat.S_ISREG(info.st_mode) and info.st_size <= 1024 * 1024:
                    digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
                found[os.path.relpath(path, cwd)] = [info.st_size, info.st_mtime_ns, digest]
            except OSError:
                found[os.path.relpath(path, cwd)] = None

        for line in lines:
            if not line.startswith(("!! ", "?? ")):
                continue
            path = os.path.join(cwd, line[3:])
            if os.path.isdir(path) and not os.path.islink(path):
                for root, dirs, names in os.walk(path):
                    dirs[:] = [d for d in dirs if d != ".git"]
                    for name in names:
                        record(os.path.join(root, name))
            else:
                record(path)
        return found

    def _map_dirty(self, job):
        """Why a map may not start here (its worktree must be clean), or None. Ignored files are allowed: they are
        part of the pre-run snapshot."""
        snap = self._map_snapshot(job)
        if snap is None:
            return "git status failed"
        dirty = [line for line in snap["status"] if not line.startswith("!! ")]
        return ", ".join(line[3:] for line in dirty[:10]) if dirty else None

    def _map_changes(self, job):
        """What a map changed: empty when the worktree is exactly as it was at launch (M5)."""
        before, after = job.get("map_snapshot"), self._map_snapshot(job)
        if before is None or after is None:
            return ["(git status unavailable)"]
        changed = [line[3:] for line in sorted(set(before["status"]) ^ set(after["status"]))]
        old, new = before.get("files") or {}, after.get("files") or {}
        changed += [name for name in sorted(set(old) | set(new)) if old.get(name) != new.get(name)]
        if before["head"] != after["head"]:
            changed.append("(HEAD moved)")
        if not self._git_ok(job["cwd"], "diff", "--quiet"):
            changed.append("(unstaged changes)")
        if not self._git_ok(job["cwd"], "diff", "--cached", "--quiet"):
            changed.append("(staged changes)")
        return list(dict.fromkeys(changed))

    def _opencode_cost(self, job):
        """Cost reported so far by this run's step_finish lines (None when there are none)."""
        try:
            data = (self._job_dir(job) / "events.jsonl").read_bytes()
        except OSError:
            return None
        offset = job.get("events_offset") or 0
        usage, _ = self._usage(job, data[offset:].decode("utf-8", errors="replace").split("\n"))
        return usage["cost_usd"]

    def _opencode_over_cap(self, job):
        if job.get("agent") != "opencode" or not job.get("max_cost_usd"):
            return False
        try:
            spent = self._opencode_cost(job)
        except Exception as exc:
            self.audit("monitor_error", "%s: cost: %s" % (job.get("id"), error_line(exc)))
            return False
        return spent is not None and spent > job["max_cost_usd"]

    def _cost_cap_stop(self, job):
        """Kill the run once its reported cost passes max_cost_usd (A16); it settles as failure_reason cost_cap."""
        job["cost_cap_hit"] = True
        self._timeout(job, "Run stopped: cost passed $%s" % job.get("max_cost_usd"), 125)

    def _tools_denied_stop(self, job, commands):
        """End a run whose policy refused all usable tools; unlike a cap, never resume or checkpoint it."""
        with self.lock:
            if job.get("state") != "running":
                return
            pid = job.get("pid")
            if self._group_ok(job):
                try:
                    self._kill_group(pid)
                except ProcessLookupError:
                    pass
                except (OSError, subprocess.SubprocessError) as exc:
                    self.audit("kill_failed", "%s: tools denied stop failed: %s" %
                               (job.get("id"), error_line(exc)))
                job["group_gone"] = self._wait_group_gone(pid, 2.0)
            else:
                self.audit("kill_skipped", "%s: pid %s is not the job's recorded group leader" %
                           (job.get("id"), pid))
                job["group_gone"] = False
            self._parse_events_safe(job)
            reason = "tools_denied" + (": " + "; ".join(commands[:5]) if commands else "")
            job.update({"state": "exited", "exit_code": 125, "ended_at": now(), "error": reason,
                        "denied_commands": list(commands[:5]),
                        "result": trim(((job.get("result") or "") + "\nRun stopped: tools denied").strip())})
            if job.get("gate"):
                job["gate"]["state"] = "skipped"
            self._save(job)

    def _timeout(self, job, message=None, code=124):
        with self.lock:
            if job.get("state") != "running":
                return
            pid = job.get("pid")
            ok = self._group_ok(job)
            if not ok:
                self.audit("kill_skipped", "%s: pid %s is not the job's recorded group leader" % (job.get("id"), pid))
            else:
                try:
                    self._kill_group(pid)
                except ProcessLookupError:
                    pass  # already gone
                except (OSError, subprocess.SubprocessError) as exc:
                    # No fallback to the bare pid: a failed group kill is when it may be someone else's process.
                    self.audit("kill_failed", "%s: group kill failed: %s" % (job.get("id"), error_line(exc)))
            job["group_gone"] = ok and self._wait_group_gone(pid, 2.0)
            if not job["group_gone"]:
                self.audit("group_survived", "%s: process group %s is still alive after the timeout" % (job.get("id"), pid))
            self._parse_events_safe(job)
            message = message or "Job timed out after %s minutes" % job.get("timeout_minutes", self.max_job_minutes)
            job.update({"state": "exited", "exit_code": code, "ended_at": now(),
                        "result": trim(((job.get("result") or "") + "\n" + message).strip())})
            if job.get("gate"):
                job["gate"]["state"] = "skipped"
            self._save(job)

    def _gate_worker(self, job):
        gate = job["gate"]
        timeout = self.gate_timeout
        try:
            proc = subprocess.Popen(
                gate["cmd"] if gate.get("raw") else gate["argv"], cwd=job["cwd"],
                shell=bool(gate.get("raw")), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=(os.name != "nt"),
            )
            with self.lock:
                gate.update({"pgid": proc.pid, "pgid_start": proc_start(proc.pid), "started_at": now()})
                self._save_quietly(job)
            try:
                out, err = proc.communicate(timeout=timeout)
                result = ("passed" if proc.returncode == 0 else "failed", proc.returncode,
                          decode_output(out) + decode_output(err))
            except subprocess.TimeoutExpired as exc:
                partial = decode_output(exc.stdout) + decode_output(exc.stderr)
                try:
                    self._kill_group(proc.pid)
                except (OSError, subprocess.SubprocessError) as kill_exc:
                    proc.kill()
                    self.audit("gate_kill_failed", "%s: %s" % (job.get("id"), error_line(kill_exc)))
                try:
                    out, err = proc.communicate(timeout=10)
                    partial = decode_output(out) + decode_output(err)
                except subprocess.TimeoutExpired:
                    self.audit("gate_output_lost", "%s: gate output not collected after kill" % job.get("id"))
                result = ("timed_out", 124, partial + "\nGate timed out after %s seconds" % timeout)
            state, code, output = result
            with self.lock:
                gate.update({"state": state, "exit_code": code, "output_tail": trim(output)})
        except Exception as exc:  # no path may leave the gate running
            with self.lock:
                gate.update({"state": "error", "exit_code": None,
                             "output_tail": trim("Gate worker failed: %s" % error_line(exc))})
        finally:
            try:
                with self.lock:
                    gate.pop("pgid", None)
                    gate.pop("pgid_start", None)
                    self._save_quietly(job)
            finally:
                with self.lock:
                    self.gate_threads.discard(job["id"])

    def _save_quietly(self, job):
        try:
            self._save(job)
        except Exception as exc:  # the thread id must still be discarded
            try:
                self.audit("gate_save_failed", "%s: %s" % (job.get("id"), error_line(exc)))
            except Exception as audit_exc:
                # Must not raise: the caller is a finally-path that frees the gate thread id. Leave a trace on stderr.
                print("gate save/audit failed for %s: %s" % (job.get("id"), error_line(audit_exc)), file=sys.stderr)

    def _gate_commit(self, job):
        """HEAD of the job's worktree when the gate starts; None on any failure (never breaks the gate)."""
        try:
            result = subprocess.run(["git", "-C", job["cwd"], "rev-parse", "HEAD"],
                                    capture_output=True, text=True, timeout=10)
            value = result.stdout.strip()
            return value if result.returncode == 0 and value else None
        except Exception:
            return None

    def _start_gate(self, job):
        gate = job["gate"]
        if (gate.get("raw") is True or not gate.get("argv")) and not self.allow_raw_gates:
            gate.update({"raw": True, "state": "failed", "exit_code": None,
                         "output_tail": "raw gate commands are disabled on this node"})
            self._save(job)
            return
        commit = self._gate_commit(job)
        with self.lock:
            if gate.get("state") == "running" or job["id"] in self.gate_threads:
                return
            gate.update({"state": "running", "exit_code": None, "output_tail": "", "commit": commit})
            self.gate_threads.add(job["id"])
            try:
                self._save(job)
                threading.Thread(target=self._gate_worker, args=(job,), name="gate-" + job["id"], daemon=True).start()
            except Exception as exc:
                self.gate_threads.discard(job["id"])
                gate.update({"state": "error", "exit_code": None,
                             "output_tail": trim("Gate could not start: %s" % error_line(exc))})
                self._save_quietly(job)

    def _handoff_source(self, body, repo):
        """(base_branch, source job) for a handoff job, or (None, None). The new worktree starts from the source's
        checkpoint branch; refused unless that branch is a fleet task branch of a job this runner ran in the
        same repo, and it exists."""
        base_branch, source_id = body.get("base_branch"), body.get("source_job")
        if base_branch is None and source_id is None:
            return None, None
        if not isinstance(base_branch, str) or not HANDOFF_BRANCH.fullmatch(base_branch):
            self.audit("handoff_denied", "base_branch is not a fleet task branch")
            raise HttpError(400, "base_branch must be a fleet task branch (fleet/t-xxxxxxxx)")
        if not isinstance(source_id, str) or not JOB_ID.fullmatch(source_id):
            raise HttpError(400, "base_branch needs source_job")
        source = self.jobs.get(source_id)
        if source is None:
            raise HttpError(400, "source job not found")
        if str(source.get("error") or "").startswith("tools_denied:"):
            raise HttpError(409, "tools_denied: this task cannot be handed off")
        if not repo or not body.get("worktree"):
            raise HttpError(400, "a handoff job needs a repo and its own worktree")
        if not source.get("repo") or self._comparable(source["repo"]) != self._comparable(repo):
            self.audit("handoff_denied", "source job is in another repo")
            raise HttpError(400, "source job is in another repo")
        if source.get("branch") != base_branch:
            raise HttpError(400, "base_branch is not the source job's branch")
        found = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", "refs/heads/" + base_branch],
                               capture_output=True, text=True, timeout=15)
        if found.returncode:
            raise HttpError(400, "base_branch does not exist")
        return base_branch, source

    def _continue_source(self, body, repo, base_branch):
        """The capped job a `continue_job` request carries on from, or None. Only a capped job of this runner that
        still owns its worktree, in the same repo, can be continued."""
        source_id = body.get("continue_job")
        if source_id is None:
            return None
        if base_branch is not None:
            raise HttpError(400, "continue_job can't be combined with base_branch")
        if not isinstance(source_id, str) or not JOB_ID.fullmatch(source_id):
            raise HttpError(400, "invalid continue_job")
        source = self.jobs.get(source_id)
        if source is None:
            raise HttpError(400, "continue_job: job not found")
        if source.get("state") != "capped":
            raise HttpError(400, "continue_job: only a capped job can be continued")
        if not source.get("worktree") or not source.get("cwd") or not Path(source["cwd"]).is_dir():
            raise HttpError(400, "continue_job: the job has no worktree left")
        if source.get("worktree_moved_to"):
            raise HttpError(409, "continue_job: the worktree was already carried on by " + source["worktree_moved_to"])
        if (not repo or not body.get("worktree") or not source.get("repo")
                or self._comparable(source["repo"]) != self._comparable(repo)):
            raise HttpError(400, "continue_job: needs the same repo and a worktree")
        if source.get("agent") != body.get("agent"):
            raise HttpError(400, "continue_job: the agent must stay the same")
        return source

    def commits(self, job):
        """The branch's commits since the job's base (git log --oneline), for a continuation prompt."""
        cwd = job.get("cwd") or ""
        if not cwd or not Path(cwd).is_dir():
            raise HttpError(400, "job has no working directory")
        args = ["git", "-C", cwd, "log", "--oneline", "-n", "20"]
        if job.get("base"):
            args.append(job["base"] + "..HEAD")
        done = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=30)
        if done.returncode:
            raise HttpError(500, trim(done.stderr or "git log failed"))
        return {"log": done.stdout[-8000:]}

    def _make_worktree(self, job_id, repo, policy=None, start=None):
        repo = self.check_path(repo, policy)
        self._check_git_common_dir(repo, policy)
        base = subprocess.run(
            ["git", "-C", repo, "rev-parse", start or "HEAD"], capture_output=True,
            text=True, timeout=15,
        )
        if base.returncode:
            raise HttpError(400, "repo is not a git repository")
        target = self.worktrees_dir / job_id
        branch = "fleet/" + job_id
        made = subprocess.run(
            ["git", "-C", repo, "worktree", "add", "-b", branch, str(target)] + ([start] if start else []),
            capture_output=True, text=True, timeout=60,
        )
        if made.returncode:
            raise HttpError(400, trim(made.stderr.strip() or "could not create worktree"))
        return repo, str(target), branch, base.stdout.strip()

    def create(self, body):
        unknown = sorted(set(body) - JOB_REQUEST_KEYS)
        if unknown:
            self.audit("bad_field", "unknown job field: " + unknown[0])
            raise HttpError(400, "unknown job field: " + unknown[0])
        job_id = body.get("id")
        agent = body.get("agent")
        mode = body.get("mode")
        if not isinstance(job_id, str) or not JOB_ID.match(job_id):
            raise HttpError(400, "invalid job id")
        if agent not in ("claude", "codex", "opencode", "ollama"):
            raise HttpError(400, "unknown agent")
        if agent == "opencode":
            # Build and fix may write; map and audit are read-only and run with the plan agent.
            if body.get("kind") in ("map", "audit"):
                if mode != "read-only":
                    raise HttpError(400, "%s is read-only: use mode=read-only" % body.get("kind"))
                body["gate"] = None
                body["gate_args"] = None
            elif mode not in ("auto-edit", "full"):
                raise HttpError(400, "opencode is build/fix/map, plus read-only audit: use auto-edit or full mode")
            if isinstance(body.get("model"), str) and body["model"].lower().endswith("-free"):
                raise HttpError(400, "free opencode models are refused")
            if body.get("kind") not in OPENCODE_KINDS:
                raise HttpError(400, "opencode is build/fix/map, plus read-only audit: kind must be build, fix, map or audit")
            cap = body.get("max_cost_usd")
            if cap is not None and (isinstance(cap, bool) or not isinstance(cap, (int, float)) or cap <= 0):
                raise HttpError(400, "max_cost_usd must be a positive number")
        engine = body.get("engine", "ollama")
        if agent == "ollama" and engine not in ("ollama", "dmr"):
            raise HttpError(400, "unknown engine")
        if agent != "ollama" and body.get("engine") is not None:
            raise HttpError(400, "engine is only valid for local-model jobs")
        if agent == "ollama" and engine == "dmr" and engine not in self.engine_adapters:
            raise HttpError(400, "dmr engine is unavailable")
        if mode not in MODE_RANK:
            raise HttpError(400, "invalid mode")
        if MODE_RANK[mode] > MODE_RANK[self.max_mode]:
            self.audit("mode_denied", "requested mode exceeded max_mode")
            raise HttpError(403, "requested mode exceeds runner max_mode")
        if not isinstance(body.get("prompt"), str):
            raise HttpError(400, "prompt is required")
        instructions = body.get("instructions", "")
        if not isinstance(instructions, str) or len(instructions.encode("utf-8")) > 32 * 1024:
            raise HttpError(400, "instructions must be a string no larger than 32 KB")
        policy = validate_job_policy(body.get("policy", {}))
        policy_hash = body.get("policy_hash")
        if policy_hash is not None and (not isinstance(policy_hash, str) or len(policy_hash) > 128):
            raise HttpError(400, "invalid policy_hash")
        if body.get("effort") is not None and body["effort"] not in EFFORTS:
            raise HttpError(400, "effort must be low, medium or high")
        tools = body.get("tools")
        if tools is not None and (not isinstance(tools, list) or any(
                not isinstance(tool, str) or not TOOL_NAME.fullmatch(tool) for tool in tools)):
            raise HttpError(400, "tools must be a list of tool names")
        if (tools is not None and agent == "claude" and not self._review_tools({"tools": tools, "policy": policy})
                and not self._has_flag("claude", "--tools")):
            # The effective list (after the policy's claude_allow narrows it) is empty. Only `--tools ""` can say
            # "no tools"; without it the restriction would be lost and the CLI's default tools would return.
            raise HttpError(400, "this Claude CLI can't run with no tools (no --tools option)")
        max_turns = body.get("max_turns")
        if max_turns is not None and (not isinstance(max_turns, int) or isinstance(max_turns, bool) or max_turns < 1):
            raise HttpError(400, "max_turns must be a positive integer")
        if body.get("kind") in LEAD_KINDS and not max_turns:
            # Part H 3.4: a lead is a chain of short capped sessions, never one growing chat.
            raise HttpError(400, "a %s task needs caps: pass max_turns (a lead is a short session with a turn and "
                                 "time limit, not a long-lived chat)" % body["kind"])
        if agent == "ollama" and not body.get("model"):
            raise HttpError(400, "model is required for ollama")
        if agent == "ollama" and engine == "dmr":
            adapter = self.engine_adapters["dmr"]
            catalog = adapter.snapshot()
            if adapter.age() is None or adapter.age() >= 10:  # reuse a fresh snapshot instead of a probe per submit
                catalog = adapter.refresh()
            if not catalog["reachable"]:
                raise HttpError(503, "dmr engine is unreachable")
            if not isinstance(body.get("model"), str) or body["model"] not in {item["reference"] for item in catalog["models"]}:
                raise HttpError(400, "model is not in the dmr catalog")
        if body.get("gate") and MODE_RANK[mode] < MODE_RANK["auto-edit"]:
            self.audit("gate_denied", "gate requested below auto-edit mode")
            raise HttpError(400, "a gate needs auto-edit or full mode")
        profile = body.get("profile")
        profile_entry = None
        if profile is not None:
            # Only an id from this runner's own config; never a path from the request.
            profile_entry = (self.profile_entry(agent, profile)
                             if isinstance(profile, str) and PROFILE_ID.fullmatch(profile) and agent != "ollama"
                             else None)
            if profile_entry is None:
                self.audit("profile_denied", "unknown profile id")
                raise HttpError(400, "unknown profile for %s on this runner" % agent)
        if not self.agents.get(agent) and not (agent == "ollama" and engine == "dmr"):
            raise HttpError(400, "%s agent is unavailable" % agent)
        gate = self._gate(body.get("gate"), body.get("gate_args"))
        repo = self.check_path(body["repo"], policy) if body.get("repo") else None
        if repo:
            self._check_git_common_dir(repo, policy)
        base_branch, source = self._handoff_source(body, repo)
        carried = self._continue_source(body, repo, base_branch)
        paths = None
        if agent == "opencode" and body.get("kind") == "map":
            paths = body.get("paths")
            if (not isinstance(paths, list) or not paths or any(
                    not isinstance(item, str) or not item or item.startswith(("/", "-")) or "\x00" in item
                    or ".." in Path(item).parts for item in paths)):
                raise HttpError(400, "map needs paths: repo-relative files or directories, without '..'")
            where = repo or (self.check_path(body["cwd"], policy) if body.get("cwd") else None)
            if not where:
                raise HttpError(400, "map needs a repo")
            listed = subprocess.run(["git", "-C", where, "ls-files", "--", *paths], capture_output=True, text=True)
            if listed.returncode != 0:
                raise HttpError(400, "map paths could not be listed with git ls-files")
            if len(listed.stdout.splitlines()) > OPENCODE_MAP_MAX_FILES:
                raise HttpError(400, "map covers more than %d tracked files: narrow paths" % OPENCODE_MAP_MAX_FILES)
        requested_cwd = None
        if body.get("cwd"):
            # A read-only review may run inside a build job's worktree (it lives under this runner's own
            # directory, which is otherwise always refused); nothing else may.
            requested_cwd = self._review_worktree(body["cwd"], mode) or self.check_path(body["cwd"], policy)
        if requested_cwd:
            self._check_git_common_dir(requested_cwd, policy)
        with self.lock:
            for current in self.jobs.values():
                self.refresh(current)
            if sum(current.get("state") == "running" for current in self.jobs.values()) >= self.max_jobs:
                self.audit("busy", "runner is at max_jobs")
                raise HttpError(429, "runner is busy")
            if job_id in self.jobs or (self.jobs_dir / job_id).exists():
                raise HttpError(409, "duplicate job id")
            job_dir = self.jobs_dir / job_id
            job_dir.mkdir(mode=0o700, parents=False)
            os.chmod(job_dir, 0o700)
            use_worktree = bool(repo and body.get("worktree"))
            branch = None
            base = None
            if carried is not None:
                # Part H 3.3: the same worktree and branch, a fresh session.
                repo, cwd, branch, base = carried["repo"], carried["cwd"], carried["branch"], carried.get("base")
                use_worktree = True
            elif use_worktree:
                try:
                    repo, cwd, branch, base = self._make_worktree(job_id, repo, policy, base_branch)
                except Exception:
                    shutil.rmtree(job_dir, ignore_errors=True)
                    raise
                if source is not None:
                    # Diff from where the source started, so its checkpointed work shows as part of this job's.
                    base = source.get("base") or base
            else:
                cwd = requested_cwd or repo
                if cwd:
                    cwd = os.path.realpath(cwd)
                else:
                    work = job_dir / "work"
                    work.mkdir(mode=0o700)
                    cwd = str(work)
                rev = subprocess.run(
                    ["git", "-C", cwd, "rev-parse", "HEAD"], capture_output=True,
                    text=True,
                )
                if rev.returncode == 0:
                    base = rev.stdout.strip()
            job = {
                "id": job_id, "agent": agent, "engine": engine if agent == "ollama" else None,
                "mode": mode, "state": "running",
                "exit_code": None, "session_id": body.get("resume_session"), "cwd": cwd,
                "worktree": use_worktree, "branch": branch, "started_at": now(),
                "ended_at": None, "result": "", "denials": [], "gate": gate,
                "runs": 1, "repo": repo, "base": base, "model": body.get("model"),
                "allowed_tools": body.get("allowed_tools") or [], "pid": None,
                "exit_file": "exit_code.1",
                "instructions": instructions, "policy": policy, "policy_hash": policy_hash,
                "effort": body.get("effort"), "tools": tools, "max_turns": max_turns,
                "profile": profile_entry["id"] if profile_entry else self.profile_of(agent),
                "account_label": profile_entry["label"] if profile_entry else None,
                # the requested profile id: what every run of this job (resumes too) uses for its environment
                "profile_id": profile_entry["id"] if profile_entry else None,
                "base_branch": base_branch, "source_job": source["id"] if source else None,
                "kind": body.get("kind") if isinstance(body.get("kind"), str) else None,
                "timeout_minutes": min(self.max_job_minutes,
                                       policy.get("limits", {}).get("task_minutes", self.max_job_minutes),
                                       *([OPENCODE_MINUTES] if agent == "opencode" else [])),
                "max_cost_usd": (body.get("max_cost_usd") or OPENCODE_MAX_COST_USD) if agent == "opencode" else None,
                "paths": paths,
            }
            job["run_started_at"] = job["started_at"]
            self.jobs[job_id] = job
            if carried is not None:
                carried["worktree_moved_to"] = job_id  # cleaning the old job up must leave the worktree
                self._save(carried)
            self._save(job)
            try:
                self._launch(job, body["prompt"], job.get("allowed_tools"), bool(body.get("resume_session")))
            except Exception as exc:
                job.update({"state": "exited", "exit_code": 127, "ended_at": now(), "result": trim(exc)})
                self._save(job)
                raise HttpError(500, "could not start agent")
            return self.public(job)

    def _lean_args(self, job, granted=()):
        """Part H 3.1: launch args of the lean worker profile (settings rendered into the job dir with the absolute
        quiet_bash path, an empty MCP config, no user settings/skills). [] when off, kindless, or the worker files
        are missing from this install (the old launch)."""
        profile = lean_profile_kind(job.get("kind"))
        if profile is None or not lean_enabled():
            return []
        try:
            module = lean_module()
            template = WORKER_DIR / ("settings-%s.json" % profile)
            if module is None or not template.is_file() or not (WORKER_DIR / "mcp-empty.json").is_file():
                return []
            settings = json.loads(template.read_text(encoding="utf-8"))
            # The settings file grants exactly what --allowedTools grants (`granted`), no more: build and test jobs
            # on any profile can then run python3 and git without approval, and a supervised job pre-approves nothing.
            perms = settings.get("permissions") if isinstance(settings.get("permissions"), dict) else {}
            perms["allow"] = list(granted or [])
            settings["permissions"] = perms
            command = shlex.join([sys.executable, str(WORKER_DIR / "quiet_bash.py")])  # quoted, absolute

            def fill(value):
                if isinstance(value, str):
                    return module.render_settings(value.replace("python3 " + module.QUIET_BASH_PLACEHOLDER, command),
                                                  str(WORKER_DIR / "quiet_bash.py"))
                if isinstance(value, list):
                    return [fill(item) for item in value]
                if isinstance(value, dict):
                    return {key: fill(item) for key, item in value.items()}
                return value
            rendered = self._job_dir(job) / "settings.json"
            rendered.write_text(json.dumps(fill(settings), indent=2), encoding="utf-8")
            return [*module.LAUNCH_ARGS, "--settings", str(rendered),
                    "--mcp-config", str(WORKER_DIR / "mcp-empty.json")]
        except Exception as exc:
            self.audit("lean_failed", "%s: %s" % (job.get("id"), error_line(exc)))
            return []

    @staticmethod
    def _policy_permits(item, permitted):
        """An entry stays if the policy lists it exactly, or lists its bare tool name (plain "Bash" covers a scoped
        Bash(git:*)). A scoped policy entry never widens a scoped or bare lean entry the policy did not list."""
        return item in permitted or str(item).split("(")[0] in permitted

    @staticmethod
    def _apply_policy_ceiling(requested, permitted):
        """Keep what the policy permits. A broader scoped policy entry (Bash(git:*)) covers a narrower lean rule
        (Bash(git status:*)); the policy's own entry is granted in its place, once, as before the rules were split."""
        out = []
        for item in requested:
            if JobManager._policy_permits(item, permitted):
                keep = item
            else:
                keep = None
                inner = str(item)[5:-1] if str(item).startswith("Bash(") and str(item).endswith(")") else None
                for entry in permitted:
                    if inner and entry.startswith("Bash(") and entry.endswith(":*)") and (
                            inner.startswith(entry[5:-3] + " ") or inner.startswith(entry[5:-3] + ":")):
                        keep = entry
                        break
            if keep is not None and keep not in out:
                out.append(keep)
        return out

    @staticmethod
    def _lean_grant(tools, mode):
        """What a lean job's tool list pre-approves, by mode (Part H 3.1). supervised: nothing, every call needs
        approval. read-only: the read tools. auto-edit/full: the list with Bash scoped to the rules in
        profile.BASH_RULES (python3, git, uv run, the gate's runners), not every shell command."""
        if mode == "supervised":
            return []
        if mode == "read-only":
            return [item for item in tools if item in ("Read", "Grep", "Glob")]
        rules = list(getattr(lean_module(), "BASH_RULES", ()) or ["Bash"])
        out = []
        for item in tools:
            out.extend(rules if item == "Bash" else [item])
        return out

    @staticmethod
    def _lean_tools(job):
        """Part H 3.1/3.7: the tool list of the job's kind (profile.TOOLS), narrowed by the policy's claude_allow;
        None for a job with no kind, lean launch off, or no worker files."""
        profile = lean_profile_kind(job.get("kind"))
        if profile is None or not lean_enabled():
            return None
        try:
            module = lean_module()
        except Exception:
            return None
        tools = list(getattr(module, "TOOLS", {}).get(profile) or []) if module else []
        permitted = ((job.get("policy") or {}).get("tools") or {}).get("claude_allow")
        if permitted is not None:
            names = {str(item).split("(")[0] for item in permitted}
            tools = [item for item in tools if item in names]
        return tools or None

    @staticmethod
    def _git_writable_roots(job, mode, sandbox, resume=False):
        """Codex workspace-write: a linked worktree's git dir (<repo>/.git/worktrees/<id>) lives outside the cwd, so
        `git commit` fails creating index.lock there. Add that dir and the common dir as `--add-dir` (listed by
        `codex exec --help`). Never for read-only, full (no sandbox) or when cwd is not a git checkout."""
        if sandbox != "workspace-write" or mode == "full" or not job.get("cwd"):
            return []
        roots = []
        for opt in ("--absolute-git-dir", "--git-common-dir"):
            try:
                done = subprocess.run(["git", "-C", job["cwd"], "rev-parse", opt], capture_output=True, text=True,
                                      timeout=10)
            except (OSError, subprocess.SubprocessError):
                continue
            path = done.stdout.strip() if done.returncode == 0 else ""
            if path:
                path = str((Path(job["cwd"]) / path).resolve())  # --git-common-dir may be relative to cwd
                if path not in roots:
                    roots.append(path)
        if not roots:
            return []
        if resume:  # `codex exec resume --help` has no --add-dir; the config override is UNVERIFIED for resume
            return ["-c", "sandbox_workspace_write.writable_roots=[%s]" % ",".join(json.dumps(r) for r in roots)]
        return [arg for root in roots for arg in ("--add-dir", root)]

    def _command(self, job, prompt, allowed_tools, resume):
        agent = job["agent"]
        mode = job["mode"]
        policy = job.get("policy") or {}
        if agent == "claude":
            cmd = [self.agents[agent], "-p", "--output-format", "stream-json", "--verbose"]
            if resume:
                cmd += ["--resume", job["session_id"]]
            if mode == "read-only":
                if not (job.get("kind") in REVIEW_KINDS and job.get("tools") is not None
                        and self._has_flag("claude", "--tools")):
                    # A review kind (it has its own read-only tool list) skips plan mode: the plan-file and
                    # ExitPlanMode instructions compete with "write your report" (review-caps spec R3).
                    cmd += ["--permission-mode", "plan"]
            elif mode == "auto-edit":
                cmd += ["--permission-mode", "acceptEdits"]
            elif mode == "full":
                cmd += ["--dangerously-skip-permissions"]
            policy_tools = policy.get("tools") or {}
            review_tools = self._review_tools(job) if job.get("tools") is not None else None  # [] means no tools
            lean_tools = self._lean_tools(job) if review_tools is None else None
            if review_tools is not None:
                requested = review_tools  # a review gets only its tool list (already narrowed by the policy)
            else:
                requested = [str(item) for item in (allowed_tools or [])]
                if not requested and lean_tools:
                    requested = self._lean_grant(lean_tools, mode)  # Part H 3.7: a Haiku test task can run Bash
                if "claude_allow" in policy_tools:
                    permitted = [str(item) for item in policy_tools["claude_allow"]]
                    if requested:  # the policy is a ceiling on what is granted, not a grant
                        requested = self._apply_policy_ceiling(requested, permitted)
                    elif mode in ("auto-edit", "full"):
                        requested = list(permitted)
                        if mode == "auto-edit":  # a plain "Bash" in the policy is only the scoped rules for a worker
                            rules = list(getattr(lean_module(), "BASH_RULES", ()) or ["Bash"])
                            requested = [r for item in requested for r in (rules if item == "Bash" else [item])]
            # The mode has the last word on every branch: supervised pre-approves nothing of its own (only what the
            # owner approved through allowed_tools), read-only never more than the read tools.
            if mode == "supervised" and (review_tools is not None or not allowed_tools):
                requested = []
            elif mode == "read-only":
                requested = [item for item in requested if str(item).split("(")[0] in ("Read", "Grep", "Glob")]
            if requested:
                cmd += ["--allowedTools", ",".join(requested)]
            if review_tools is not None and self._has_flag("claude", "--tools"):
                cmd += ["--tools", ",".join(review_tools)]
            elif lean_tools and self._has_flag("claude", "--tools"):
                cmd += ["--tools", ",".join(lean_tools)]  # the real tool set: its schemas are what fills turn 1
            if job.get("effort") and self._has_flag("claude", "--effort"):
                cmd += ["--effort", job["effort"]]
            if job.get("max_turns") and self._has_flag("claude", "--max-turns"):
                cmd += ["--max-turns", str(job["max_turns"])]
            denied = list(policy_tools.get("claude_deny") or [])
            if (policy.get("network") or {}).get("agents") == "deny":
                denied += ["WebFetch", "WebSearch"]
            denied += ["Bash(git push:*)", "Bash(git remote:*)", "Bash(git config:*)"]  # a worker never publishes, in any mode
            denied = list(dict.fromkeys(denied))
            if denied:
                cmd += ["--disallowedTools", ",".join(denied)]
            if job.get("model"):
                cmd += ["--model", job["model"]]
            cmd += self._lean_args(job, requested)
            return cmd  # prompt arrives on stdin
        if agent == "opencode":
            is_read_only = job.get("kind") in ("map", "audit")
            if is_read_only and mode != "read-only":  # also refused at submit; these tasks never write
                raise RuntimeError("%s is read-only" % job.get("kind"))
            if not is_read_only and mode not in ("auto-edit", "full"):  # also refused at submit
                raise RuntimeError("opencode is build/fix/map, plus read-only audit")
            prompt_file = self._job_dir(job) / ("prompt.%d.txt" % job["runs"])
            # Message first: `-f` takes a list and would swallow a positional that follows it. The brief itself
            # travels as a file so argv stays short. The repo's opencode.json carries the permission rules.
            cmd = [self.agents[agent], "run", "Carry out the task described in the attached file.",
                   "--format", "json", "--archived", "--standalone"]
            # A map or audit never gets `--auto` and runs as the read-only plan agent.
            cmd += ["--agent", OPENCODE_MAP_AGENT] if is_read_only else ["--auto"]
            cmd += ["--model", opencode_model(job.get("model"))]
            if resume and job.get("session_id"):
                cmd += ["--session", job["session_id"]]
            cmd += ["-f", str(prompt_file)]
            return cmd
        if agent == "codex":
            sandbox = "read-only" if mode in ("read-only", "supervised") else "workspace-write"
            network_flag = (((policy.get("network") or {}).get("agents") == "allow")
                            and self.network.get("agents") == "allow")
            if resume:
                cmd = [self.agents[agent], "exec", "resume", "--json"]
                if mode == "full":
                    cmd += ["--dangerously-bypass-approvals-and-sandbox"]
                else:
                    cmd += ["-c", 'sandbox_mode="%s"' % sandbox]
                if job.get("model"):
                    cmd += ["--model", job["model"]]
                if network_flag:
                    cmd += ["-c", "sandbox_workspace_write.network_access=true"]
                cmd += self._git_writable_roots(job, mode, sandbox, resume=True)
                if job.get("effort"):
                    cmd += ["-c", 'model_reasoning_effort="%s"' % job["effort"]]  # per run, never in config.toml
                cmd += [job["session_id"], "-"]  # "-": prompt from stdin
            else:
                cmd = [self.agents[agent], "exec", "--json"]
                if mode == "full":
                    cmd += ["--dangerously-bypass-approvals-and-sandbox"]
                else:
                    cmd += ["-s", sandbox]
                if job.get("model"):
                    cmd += ["--model", job["model"]]
                if network_flag:
                    cmd += ["-c", "sandbox_workspace_write.network_access=true"]
                cmd += self._git_writable_roots(job, mode, sandbox)
                if job.get("effort"):
                    cmd += ["-c", 'model_reasoning_effort="%s"' % job["effort"]]  # per run, never in config.toml
                cmd.append("-")  # "-": prompt from stdin
            return cmd
        engine = job.get("engine") or "ollama"
        request_path = self._job_dir(job) / ("%s-request.%d.json" % (engine, job["runs"]))
        if engine == "dmr":
            atomic_json(request_path, {
                "url": self.engine_adapters["dmr"].base_url, "model": job["model"], "prompt": prompt,
                "instructions": job.get("instructions") or "",
            }, 0o600)
            return [sys.executable, str(Path(__file__).resolve()), "--openai-worker", str(request_path)]
        atomic_json(request_path, {"url": self.ollama_url, "model": job["model"], "prompt": prompt,
                                   "instructions": job.get("instructions") or "",
                                   "keep_alive": self.keep_alive_for(job)}, 0o600)
        return [sys.executable, str(Path(__file__).resolve()), "--ollama-worker", str(request_path)]

    def _launch(self, job, prompt, allowed_tools, resume):
        delivered = prompt
        if job["agent"] != "ollama" and job.get("instructions"):
            delivered = ("<fleet-instructions>\n" + job["instructions"]
                         + "\n</fleet-instructions>\n\n" + prompt)
        if job["agent"] == "opencode":
            problem = opencode_project_config_problem(job["cwd"])
            if problem:  # fail closed: nothing of the repo's config may load before the fleet policy applies
                message = ("opencode_project_config: refused to launch, the target repo carries its own OpenCode "
                           "config (%s). Remove it, or run this task on another agent." % problem)
                job.update({"state": "exited", "exit_code": 126, "ended_at": now(), "config_refused": message,
                            "error": message, "result": trim(message), "usage": None})
                if job.get("gate"):
                    job["gate"]["state"] = "skipped"
                self.audit("opencode_project_config", "%s: %s" % (job.get("id"), error_line(problem)))
                self._save(job)
                return
        if job["agent"] == "opencode" and job.get("kind") in ("map", "audit"):
            dirty = self._map_dirty(job)
            if dirty:  # fail closed before launch: a map's changes can't be told from a dirty worktree afterwards
                message = "opencode_dirty_worktree: a read-only opencode task needs a clean worktree (%s)" % dirty
                job.update({"state": "exited", "exit_code": 126, "ended_at": now(), "config_refused": message,
                            "error": message, "result": trim(message), "usage": None})
                self.audit("opencode_dirty_worktree", "%s: %s" % (job.get("id"), error_line(dirty)))
                self._save(job)
                return
        cmd = self._command(job, delivered, allowed_tools, resume)
        job_dir = self._job_dir(job)
        exit_path = job_dir / job["exit_file"]
        prompt_path = job_dir / ("prompt.%d.txt" % job["runs"])
        if job["agent"] == "opencode":
            if job.get("kind") not in OPENCODE_KINDS:
                raise RuntimeError("opencode is build/fix/map, plus read-only audit")
            delivered = redact_text(delivered)  # the brief leaves the machine: strip anything key-like first
        fd = os.open(prompt_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(delivered)
        # OpenCode gets the brief only as `-f <file>`; nothing is piped on stdin.
        prompt_in = subprocess.DEVNULL if job["agent"] == "opencode" else open(prompt_path, "rb")
        events_path = job_dir / "events.jsonl"
        try:
            job["events_offset"] = events_path.stat().st_size  # usage counts this run only
        except OSError:
            job["events_offset"] = 0
        job.update({"usage": None, "num_turns": None, "error": None, "limits_applied": self.limits_applied(job)})
        if job["agent"] == "opencode":
            job["cost_prior"] = job.get("cost_total") or 0.0  # spend of earlier runs of this task
            job["cost_cap_hit"] = False
            job["wrote_files"] = None
            if job.get("kind") in ("map", "audit"):
                job["map_snapshot"] = self._map_snapshot(job)  # what a map must leave exactly as it found it
        raw = open(events_path, "ab", buffering=0)
        env = self.agent_env(job["agent"], os.environ.copy(), job.get("profile_id"))
        env["PATH"] = agent_search_path()
        if job["agent"] == "opencode" and job.get("kind") in ("map", "audit"):
            env["OPENCODE_CONFIG_CONTENT"] = json.dumps(OPENCODE_MAP_POLICY)
        if job["agent"] == "claude" and lean_profile_kind(job.get("kind")) and lean_enabled():
            env["FLEET_JOB_DIR"] = str(job_dir)  # quiet_bash saves full test output here
        try:
            if os.name == "nt":
                # Keeping command arguments out of the batch file avoids quoting prompts twice.
                wrapper_path = job_dir / ("run.%d.cmd" % job["runs"])
                env["FLEET_EXIT_FILE"] = str(exit_path)
                wrapper_path.write_text(
                    ('@echo off\n%*\nset "fleet_code=%errorlevel%"\n'
                     '>"%FLEET_EXIT_FILE%" echo %fleet_code%\n'),
                    encoding="utf-8",
                )
                flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
                process = subprocess.Popen(
                    ["cmd.exe", "/d", "/c", str(wrapper_path), *cmd],
                    cwd=job["cwd"], env=env, stdin=prompt_in, stdout=raw,
                    stderr=subprocess.STDOUT, creationflags=flags, close_fds=True,
                )
            else:
                wrapper = "%s; code=$?; printf '%%s\\n' \"$code\" > %s" % (
                    shlex.join(cmd), shlex.quote(str(exit_path)),
                )
                process = subprocess.Popen(
                    ["/bin/sh", "-c", wrapper], cwd=job["cwd"], env=env,
                    stdin=prompt_in, stdout=raw, stderr=subprocess.STDOUT,
                    start_new_session=True, close_fds=True,
                )
        finally:
            raw.close()
            if prompt_in is not subprocess.DEVNULL:
                prompt_in.close()
        job["pid"] = process.pid
        job["pgid"] = process.pid  # a session leader (start_new_session): its group id is its pid
        job["pid_start"] = proc_start(process.pid) or None  # identity for _group_ok (pid reuse)
        job["group_gone"] = None
        self._save(job)
        self._start_monitor(job, process)

    def message(self, job, body):
        text = body.get("text")
        if not isinstance(text, str) or not text:
            raise HttpError(400, "text is required")
        if "profile" in body:
            raise HttpError(400, "a resumed job keeps the profile it started with")
        if job.get("profile_id") and self.profile_entry(job["agent"], job["profile_id"]) is None:
            # Its session lives in that profile; under another one it would not be found.
            raise HttpError(409, "this job's profile is no longer configured on this runner")
        self._settle_group(job)
        with self.lock:
            self.refresh(job)
            if job["state"] == "running":
                raise HttpError(409, "job is running")
            self._refuse_if_group_alive(job)
            if str(job.get("error") or "").startswith("tools_denied:"):
                raise HttpError(409, "tools_denied: this task cannot be resumed")
            if not job.get("session_id") or job["agent"] == "ollama":
                raise HttpError(409, "job has no resumable session")
            cap = token_caps(job.get("kind")).get("context")
            last = job.get("last_context")
            if (job.get("kind") in REVIEW_KINDS and cap and isinstance(last, int) and not isinstance(last, bool)
                    and last >= CONTEXT_RESUME_SHARE * cap):
                raise HttpError(409, CONTEXT_CAPPED_TEXT)  # resuming would pass the cap on its first turn
            if (job["agent"] == "opencode" and job.get("max_cost_usd")
                    and (job.get("cost_total") or 0) >= job["max_cost_usd"]):
                raise HttpError(409, "opencode_cost_cap: this task has already cost $%s of its $%s cap"
                                % (round(job.get("cost_total") or 0, 4), job["max_cost_usd"]))
            mode = body.get("mode") or job["mode"]
            if mode not in MODE_RANK:
                raise HttpError(400, "invalid mode")
            if MODE_RANK[mode] > MODE_RANK[self.max_mode]:
                self.audit("mode_denied", "requested resume mode exceeded max_mode")
                raise HttpError(403, "requested mode exceeds runner max_mode")
            effort = body.get("effort")
            if effort is not None and effort not in EFFORTS:
                raise HttpError(400, "effort must be low, medium or high")
            if effort:
                job["effort"] = effort
            job.update({
                "mode": mode, "state": "running", "exit_code": None,
                "ended_at": None, "runs": job["runs"] + 1,
                "allowed_tools": body.get("allowed_tools") or [],
                "exit_file": "exit_code.%d" % (job["runs"] + 1),
                "run_started_at": now(), "group_gone": None,
            })
            if job.get("gate"):
                job["gate"].update({"state": "pending", "exit_code": None, "output_tail": "", "restarts": 0,
                                    "commit": None})
            self._save(job)
            try:
                self._launch(job, text, job["allowed_tools"], True)
            except Exception as exc:
                job.update({"state": "exited", "exit_code": 127, "ended_at": now(), "result": trim(exc)})
                self._save(job)
                raise HttpError(500, "could not resume agent")
            return self.public(job)

    def cancel(self, job):
        with self.lock:
            self.refresh(job)
            if job["state"] == "running":
                # SIGTERM, then SIGKILL to the whole group; "cancelled" stays, but group_gone says whether the
                # runner saw every process in the group disappear (12.9: only then may the controller reroute).
                self._reap_group(job, graceful=True)
                job.update({"state": "cancelled", "ended_at": now()})
                self._parse_events_safe(job)
                self._save(job)
            return self.public(job)

    def cleanup(self, job):
        with self.lock:
            self.refresh(job)
            if job["state"] == "running":
                raise HttpError(409, "job is running")
            if job.get("worktree") and not job.get("worktree_moved_to") and Path(job["cwd"]).exists():
                # Keep the agent's uncommitted work on its branch before the worktree goes away.
                # Any git failure aborts the cleanup: never force-remove a worktree we couldn't save.
                git = ["git", "-C", job["cwd"], "-c", "user.name=AI Fleet", "-c", "user.email=fleet@localhost"]

                def run_git(*args):
                    out = subprocess.run(git + list(args), capture_output=True, text=True, timeout=120)
                    if out.returncode:
                        raise HttpError(500, trim(out.stderr or "git %s failed; worktree kept" % args[0]))
                    return out.stdout

                if run_git("status", "--porcelain").strip():
                    run_git("add", "-A")
                    run_git("commit", "--no-verify", "-m", "fleet: work from task " + job["id"])
                    if run_git("status", "--porcelain").strip():
                        raise HttpError(500, "worktree still has unsaved changes; kept it")
                removed = subprocess.run(
                    ["git", "-C", job["repo"], "worktree", "remove", "--force", job["cwd"]],
                    capture_output=True, text=True, timeout=60,
                )
                if removed.returncode:
                    raise HttpError(500, trim(removed.stderr or "could not remove worktree"))
            return self.public(job)

    @staticmethod
    def _secret_path(relative, denied):
        name, folded = relative.rsplit("/", 1)[-1].casefold(), relative.casefold()
        return (any(fnmatch.fnmatch(name, pattern.casefold()) for pattern in CHECKPOINT_SECRET_GLOBS)
                or any(fnmatch.fnmatch(folded, pattern.casefold()) for pattern in denied))

    def _checkpoint_guard(self, job, allow_running=False):
        """Return a verified worktree/branch, refusing unsafe checkpoint targets."""
        if not allow_running and job.get("state") == "running":
            raise HttpError(409, "job is running")
        cwd = job.get("cwd")
        if not job.get("worktree") or not cwd or not Path(cwd).is_dir():
            raise HttpError(409, "job has no worktree")
        if self._group_ok(job) and group_alive(job.get("pid")):
            raise HttpError(409, "the job's process group is still alive")
        branch = "fleet/" + job["id"]

        def git(*args, check=True):
            out = subprocess.run(["git", "-C", cwd, "-c", "core.hooksPath=/dev/null",
                                  "-c", "core.fsmonitor=false", *args], capture_output=True, text=True,
                                 errors="replace", timeout=120)
            if check and out.returncode:
                raise HttpError(500, trim(out.stderr or "git %s failed" % args[0], 500))
            return out

        head = git("symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
        if head != "refs/heads/" + branch or job.get("branch") != branch:
            raise HttpError(409, "worktree is not on its own branch %s" % branch)
        git_dir = Path(git("rev-parse", "--absolute-git-dir").stdout.strip())
        for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "index.lock"):
            if (git_dir / name).exists():
                raise HttpError(409, "worktree is mid-merge, mid-rebase or locked")
        return cwd, branch, git

    def _checkpoint_worktree(self, job, message, tail=None, allow_running=False):
        """Stage safe WIP, optionally add an untracked progress note, and commit it."""
        cwd, branch, git = self._checkpoint_guard(job, allow_running)
        git("add", "-A")
        # Keep porcelain machine-readable: paths can contain whitespace and newlines.
        status = git("status", "--porcelain=v1", "-z", "--untracked-files=all")
        status_paths = [entry[3:] for entry in status.stdout.split("\0") if len(entry) >= 4]
        staged = [path for path in git("diff", "--cached", "--name-only", "-z").stdout.split("\0") if path]
        denied = []
        for path in ((job.get("policy") or {}).get("filesystem") or {}).get("denied") or []:
            full = os.path.realpath(os.path.expanduser(path))
            if self._within(full, cwd):
                denied.append(os.path.relpath(full, os.path.realpath(cwd)).replace(os.sep, "/") + "*")
        excluded = sorted(path for path in staged if self._secret_path(path, denied))
        if excluded:
            git("--literal-pathspecs", "reset", "-q", "--", *excluded)
        staged = [path for path in git("diff", "--cached", "--name-only", "-z").stdout.split("\0") if path]
        if not staged or not status_paths:
            return {"sha": git("rev-parse", "HEAD").stdout.strip(), "committed": False,
                    "excluded": excluded, "branch": branch, "stat": ""}
        progress = Path(cwd) / "FLEET-PROGRESS.md"
        tracked = git("ls-files", "--error-unmatch", "--", "FLEET-PROGRESS.md", check=False).returncode == 0
        if tail is not None and not tracked and not progress.exists():
            lines = ["# Fleet progress", "", "## Changed files", ""]
            lines.extend("- " + path for path in staged)
            lines.extend(["", "## Agent message tail", "", error_line(tail, 2000) if tail else "No assistant message was recorded.", ""])
            progress.write_text("\n".join(lines), encoding="utf-8")
            git("add", "--", "FLEET-PROGRESS.md")
        committed = subprocess.run(
            ["git", "-C", cwd, "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
             "-c", "commit.gpgsign=false", "-c", "user.name=AI Fleet", "-c", "user.email=fleet@localhost",
             "commit", "-q", "--no-verify", "--no-gpg-sign", "-m", message],
            capture_output=True, text=True, errors="replace", timeout=120)
        if committed.returncode:
            git("reset", "-q", check=False)
            raise HttpError(500, trim(committed.stderr or "checkpoint commit failed", 500))
        sha = git("rev-parse", "HEAD").stdout.strip()
        stat = git("show", "--stat", "--format=", sha).stdout
        return {"sha": sha, "committed": True, "excluded": excluded, "branch": branch, "stat": trim(stat, 4000)}

    def checkpoint(self, job, body=None):
        """Commit a stopped job's uncommitted work on its own branch, for a handoff (docs/SPEC-limit-handoff.md
        4.3 step 2). Secret-looking and policy-denied paths stay out and are reported. No hooks, no signing."""
        body = body or {}
        label = body.get("label") if isinstance(body.get("label"), str) else ""
        label = re.sub(r"[^A-Za-z0-9._:/ -]", "", label)[:80] or job.get("agent") or "agent"
        self._settle_group(job)
        with self.lock:
            self.refresh(job)
            out = self._checkpoint_worktree(job, "checkpoint: stopped at usage limit (%s)" % label)
            if out["committed"]:
                self.audit("checkpoint", "job %s checkpointed (%d paths left out)" %
                           (job["id"], len(out["excluded"])))
            return out

    def log(self, job, offset):
        self.refresh(job)
        raw_path = self._job_dir(job) / "events.jsonl"
        lines = []
        try:
            raw_lines = raw_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            raw_lines = []
        for raw_line in raw_lines:
            try:
                event = json.loads(raw_line)
            except ValueError:
                if raw_line.strip():
                    lines.append("error: " + raw_line.strip())
                continue
            if not isinstance(event, dict):
                lines.append(raw_line.strip())
                continue
            event_type = event.get("type", "event")
            if event_type == "assistant":
                for block in (event.get("message") or {}).get("content") or []:
                    if block.get("type") == "text":
                        lines.append(block.get("text", ""))
                    elif block.get("type") == "tool_use":
                        lines.append("tool %s: %s" % (block.get("name", ""), json.dumps(block.get("input"))))
            elif event_type == "result":
                if event.get("result"):
                    lines.append(str(event["result"]))
                if event.get("is_error") and event.get("error"):
                    lines.append("error: " + str(event["error"]))
            elif event_type in ("item.started", "item.completed", "item.updated"):
                item = event.get("item") if isinstance(event.get("item"), dict) else {}
                if item.get("type") == "agent_message" and item.get("text"):
                    lines.append(str(item["text"]))
                elif item.get("type") in ("command_execution", "mcp_tool_call", "tool_call"):
                    # Codex reports each tool call when it starts and again when it completes:
                    # show the call once, then its output.
                    if event_type == "item.started":
                        label = item.get("command") or item.get("name") or item.get("server") or item.get("type")
                        lines.append("tool: " + str(label))
                    elif event_type == "item.completed" and item.get("aggregated_output"):
                        lines.append(str(item["aggregated_output"]).rstrip()[-4000:])
            elif event_type == "error":
                lines.append("error: " + str(event.get("message") or event))
            elif event_type == "ollama.result":
                lines.append(str(event.get("text") or ""))
        data = ("\n".join(line for line in lines if line) + ("\n" if lines else "")).encode("utf-8")
        offset = min(max(offset, 0), len(data))
        return {"offset": len(data), "text": data[offset:].decode("utf-8", errors="replace")}

    def _tree(self, job):
        """Hash of the job's working tree as it is now (untracked files included, ignored ones not). Uses a
        temporary GIT_INDEX_FILE, so the job's own index is never touched."""
        index = self._job_dir(job) / ("tree-index.%d" % time.time_ns())
        env = dict(os.environ, GIT_INDEX_FILE=str(index))
        try:
            done = None
            # Start from HEAD's tree so tracked files that match .gitignore stay in; then take the worktree as is.
            for args in (["git", "read-tree", "HEAD"], ["git", "add", "-A"], ["git", "write-tree"]):
                done = subprocess.run(args, cwd=job["cwd"], env=env, capture_output=True, text=True,
                                      errors="replace", timeout=120)
                if done.returncode:
                    raise HttpError(500, trim(done.stderr or "git %s failed" % args[1]))
            return done.stdout.strip()
        finally:
            for path in (index, Path(str(index) + ".lock")):
                try:
                    path.unlink()
                except OSError:
                    pass

    def tree(self, job):
        inside = subprocess.run(["git", "-C", job["cwd"], "rev-parse", "--show-toplevel"], capture_output=True,
                                text=True)
        if inside.returncode:
            raise HttpError(400, "job cwd is not a git repository")
        return {"tree": self._tree(job)}

    def diff(self, job, since=None):
        cwd = job["cwd"]
        inside = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True,
            text=True,
        )
        if inside.returncode:
            raise HttpError(400, "job cwd is not a git repository")
        base = job.get("base") or "HEAD"

        def git_output(args, allow_difference=False):
            result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, errors="replace")
            if result.returncode and not (allow_difference and result.returncode == 1):
                raise HttpError(500, trim(result.stderr or "git diff failed"))
            return result.stdout

        if since is not None:
            # The change since an earlier tree hash (a re-review sees only this delta).
            if not isinstance(since, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", since):
                raise HttpError(400, "since must be a tree hash")
            current = self._tree(job)
            stat = git_output(["git", "diff", "--stat", since, current, "--"])
            patch = git_output(["git", "diff", "--no-ext-diff", since, current, "--"])
            return {"stat": stat[-200000:], "diff": patch[-200000:], "tree": current}

        stat = git_output(["git", "diff", "--stat", base, "--"])
        patch = git_output(["git", "diff", "--no-ext-diff", base, "--"])
        untracked_text = git_output(["git", "ls-files", "--others", "--exclude-standard", "-z"])
        for relative in [item for item in untracked_text.split("\0") if item]:
            path = str(Path(cwd) / relative)
            stat += git_output(["git", "diff", "--no-index", "--stat", "--", os.devnull, path], True)
            patch += git_output(["git", "diff", "--no-index", "--", os.devnull, path], True)
        return {"stat": stat[-200000:], "diff": patch[-200000:]}


def free_disk_gb(path):
    """Free disk in GB; FLEET_FREE_DISK_GB overrides it (tests, like FLEET_RAM_GB)."""
    configured = os.environ.get("FLEET_FREE_DISK_GB")
    if configured:
        try:
            value = float(configured)
            if math.isfinite(value) and value >= 0:
                return value
        except ValueError:
            pass
    return shutil.disk_usage(path).free / 1e9


def system_ram_gb():
    configured = os.environ.get("FLEET_RAM_GB")
    if configured:
        try:
            value = float(configured)
            if math.isfinite(value) and value > 0:
                return value
        except ValueError:
            pass
    try:
        if os.name == "nt":
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("memory_load", ctypes.c_ulong),
                            ("total_phys", ctypes.c_ulonglong), ("avail_phys", ctypes.c_ulonglong),
                            ("total_page", ctypes.c_ulonglong), ("avail_page", ctypes.c_ulonglong),
                            ("total_virtual", ctypes.c_ulonglong), ("avail_virtual", ctypes.c_ulonglong),
                            ("avail_extended", ctypes.c_ulonglong)]
            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return status.total_phys / 1e9
        if sys.platform == "darwin":
            result = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=3)
            if result.returncode == 0:
                return int(result.stdout.strip()) / 1e9
        pages = os.sysconf("SC_PHYS_PAGES")
        size = os.sysconf("SC_PAGE_SIZE")
        return pages * size / 1e9
    except (AttributeError, OSError, ValueError, subprocess.SubprocessError):
        return 0.0


class ModelManager:
    """Durable, node-local Ollama model operations. No controller policy can widen this config."""

    def __init__(self, root, ollama_url, config):
        self.root = Path(root)
        self.ollama_url = ollama_url.rstrip("/")
        self.registry = os.environ.get("OLLAMA_REGISTRY", "https://registry.ollama.ai/v2").rstrip("/")
        self.config = dict(config)
        self.operations_dir = self.root / "operations"
        self.operations_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.managed_path = self.root / "models.json"
        self.lock = threading.RLock()
        self.operations = {}
        self.cancelled = set()
        for path in self.operations_dir.glob("*.json"):
            operation = read_json(path)
            if isinstance(operation, dict) and isinstance(operation.get("id"), str):
                self.operations[operation["id"]] = operation
        for operation in list(self.operations.values()):
            if operation.get("state") not in FINAL_OPERATION_STATES:
                self._start(operation)

    def _managed(self):
        value = read_json(self.managed_path, [])
        if isinstance(value, dict):
            value = value.get("models", [])
        return {item for item in value if isinstance(item, str)} if isinstance(value, list) else set()

    def _save_managed(self, names):
        atomic_json(self.managed_path, sorted(names), 0o600)

    def _save(self, operation):
        atomic_json(self.operations_dir / (operation["id"] + ".json"), operation, 0o600)

    def _update(self, operation, **fields):
        with self.lock:
            if operation.get("state") == "cancelled" and fields.get("state") != "cancelled":
                return False
            operation.update(fields)
            if operation.get("state") in FINAL_OPERATION_STATES and not operation.get("ended_at"):
                operation["ended_at"] = now()
            self._save(operation)
            return True

    def _request(self, method, path, body=None, timeout=30):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(self.ollama_url + path, data=data, method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
            return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read()).get("error")
            except (ValueError, AttributeError):
                detail = None
            raise RuntimeError(detail or "Ollama returned HTTP %s" % exc.code)

    def _tags(self):
        body = self._request("GET", "/api/tags")
        return body.get("models", []) if isinstance(body.get("models"), list) else []

    def listing(self):
        version = self._request("GET", "/api/version").get("version")
        tags = self._tags()
        loaded = self._request("GET", "/api/ps").get("models", [])
        managed = self._managed()
        return {
            "engine": "ollama", "version": version, "free_disk_gb": free_disk_gb(self.root),
            "ram_gb": system_ram_gb(),
            "models": [{"name": item.get("name"), "size_gb": (item.get("size") or 0) / 1e9,
                        "digest": item.get("digest"), "managed": item.get("name") in managed}
                       for item in tags if isinstance(item, dict) and item.get("name")],
            "loaded": [{"name": item.get("name"), "size_gb": (item.get("size") or 0) / 1e9}
                       for item in (loaded if isinstance(loaded, list) else [])
                       if isinstance(item, dict) and item.get("name")],
        }

    @staticmethod
    def _params(value):
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise HttpError(400, "params must be an object")
        allowed = {"num_ctx", "temperature", "top_p", "seed", "think", "keep_alive"}
        unknown = sorted(set(value) - allowed)
        if unknown:
            raise HttpError(400, "unknown model parameter: " + unknown[0])
        def number(name, low, high):
            v = value.get(name)
            if name in value and (not isinstance(v, (int, float)) or isinstance(v, bool)
                                  or not math.isfinite(v) or v < low or v > high):
                raise HttpError(400, "invalid " + name)
        if "num_ctx" in value and (not isinstance(value["num_ctx"], int) or isinstance(value["num_ctx"], bool)
                                   or not 512 <= value["num_ctx"] <= 131072):
            raise HttpError(400, "invalid num_ctx")
        number("temperature", 0, 2)
        number("top_p", 0, 1)
        if "seed" in value and (not isinstance(value["seed"], int) or isinstance(value["seed"], bool)):
            raise HttpError(400, "invalid seed")
        if "think" in value and not isinstance(value["think"], bool):
            raise HttpError(400, "invalid think")
        if "keep_alive" in value and not valid_keep_alive(value["keep_alive"]):
            raise HttpError(400, "invalid keep_alive")
        return dict(value)

    @staticmethod
    def _validate_ref(reference):
        if not isinstance(reference, str) or not MODEL_REF.fullmatch(reference):
            raise HttpError(400, "invalid model reference")

    def _validate(self, kind, body):
        allowed = ({"ref", "params", "derived", "override_fit"} if kind == "ensure"
                   else {"ref", "derived", "confirm_preexisting"})
        unknown = sorted(set(body) - allowed)
        if unknown:
            raise HttpError(400, "unknown model field: " + unknown[0])
        self._validate_ref(body.get("ref"))
        derived = body.get("derived")
        if derived is not None and (not isinstance(derived, str) or not DERIVED_MODEL.fullmatch(derived)):
            raise HttpError(400, "invalid derived model name")
        if kind == "ensure":
            params = self._params(body.get("params"))
            override = body.get("override_fit", False)
            if not isinstance(override, bool):
                raise HttpError(400, "override_fit must be boolean")
            return params, override
        confirm = body.get("confirm_preexisting", False)
        if not isinstance(confirm, bool):
            raise HttpError(400, "confirm_preexisting must be boolean")
        return {}, confirm

    def create(self, kind, body):
        if not self.config["remote_management"]:
            raise HttpError(403, "remote model management is disabled on this node")
        params, flag = self._validate(kind, body)
        with self.lock:
            running = next((op for op in self.operations.values()
                            if op.get("state") not in FINAL_OPERATION_STATES), None)
            if (running and running.get("kind") == kind and running.get("ref") == body.get("ref")
                    and running.get("derived") == body.get("derived") and (running.get("params") or {}) == (params or {})
                    and bool(running.get("override_fit" if kind == "ensure" else "confirm_preexisting")) == bool(flag)):
                return dict(running)  # exactly the same request again: idempotent
            if running:
                raise HttpError(409, "operation %s is already running" % running["id"])
            if kind == "remove" and not flag:
                managed = self._managed()
                present = {item.get("name") for item in self._tags()}
                protected = [name for name in (body.get("derived"), body["ref"])
                             if name in present and name not in managed]
                if protected:
                    raise HttpError(409, "model is pre-existing; set confirm_preexisting to remove it")
            operation = {
                "id": "op-" + secrets.token_hex(8), "kind": kind, "ref": body["ref"],
                "derived": body.get("derived"), "state": "checking", "reason": None,
                "progress": {"completed": 0, "total": 0, "status": "checking"},
                "download_gb": None, "loaded_gb": None, "started_at": now(), "ended_at": None,
                "params": params, "override_fit": flag if kind == "ensure" else False,
                "confirm_preexisting": flag if kind == "remove" else False,
            }
            self.operations[operation["id"]] = operation
            self._save(operation)
            self._start(operation)
            return dict(operation)

    def _start(self, operation):
        target = self._ensure if operation.get("kind") == "ensure" else self._remove
        threading.Thread(target=target, args=(operation,), name=operation["id"], daemon=True).start()

    def get(self, operation_id):
        with self.lock:
            operation = self.operations.get(operation_id)
            if not operation:
                raise HttpError(404, "operation not found")
            return dict(operation)

    def all(self):
        with self.lock:
            return [dict(item) for item in sorted(self.operations.values(), key=lambda op: op.get("started_at", ""),
                                                  reverse=True)]

    def cancel(self, operation_id):
        with self.lock:
            operation = self.operations.get(operation_id)
            if not operation:
                raise HttpError(404, "operation not found")
            if operation.get("state") in FINAL_OPERATION_STATES:
                return dict(operation)
            self.cancelled.add(operation_id)
            operation.update(state="cancelled", reason="cancelled", ended_at=now())
            self._save(operation)
            return dict(operation)

    def _manifest_size(self, reference):
        repo, separator, tag = reference.rpartition(":")
        if not separator:
            repo, tag = reference, "latest"
        if "/" not in repo:
            repo = "library/" + repo
        request = urllib.request.Request("%s/%s/manifests/%s" % (self.registry, repo, tag),
                                         headers={"Accept": "application/vnd.docker.distribution.manifest.v2+json"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                manifest = json.load(response)
            size = (manifest.get("config") or {}).get("size", 0)
            size += sum(layer.get("size", 0) for layer in manifest.get("layers", []) if isinstance(layer, dict))
            return size / 1e9 if size > 0 else None
        except (OSError, ValueError, TypeError):
            return None

    def _pull(self, operation):
        request = urllib.request.Request(self.ollama_url + "/api/pull",
                                         data=json.dumps({"model": operation["ref"], "stream": True}).encode(),
                                         method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=3600) as response:
            for raw in response:
                if operation["id"] in self.cancelled or operation.get("state") == "cancelled":
                    return False
                try:
                    update = json.loads(raw)
                except ValueError:
                    continue
                if update.get("error"):
                    error = str(update["error"])
                    if "newer version" in error.lower():
                        try:
                            version = self._request("GET", "/api/version").get("version")
                        except Exception:
                            version = "unknown"
                        self._update(operation, state="blocked", reason="engine_upgrade: %s (current %s)" % (error, version))
                    else:
                        self._update(operation, state="failed", reason=error)
                    return False
                progress = {"completed": update.get("completed", 0), "total": update.get("total", 0),
                            "status": update.get("status", "pulling")}
                self._update(operation, progress=progress)
        return True

    def _ensure(self, operation):
        try:
            names = {item.get("name") for item in self._tags()}
            target = operation.get("derived") or operation["ref"]
            if operation["ref"] in names and target in names:
                self._update(operation, state="ready", progress={"completed": 0, "total": 0, "status": "already present"})
                return
            pulled = operation["ref"] not in names
            if pulled:
                size = self._manifest_size(operation["ref"])
                if size is None:
                    self._update(operation, state="blocked", reason="size unknown")
                    return
                self._update(operation, download_gb=size)
                free = free_disk_gb(self.root)
                if free < size + self.config["disk_reserve_gb"]:
                    self._update(operation, state="blocked", reason="no_space: needs %.1f GB plus %.1f GB reserve" %
                                 (size, self.config["disk_reserve_gb"]))
                    return
                need = size * 1.2 + operation.get("params", {}).get("num_ctx", 0) / 8192.0
                available = system_ram_gb() - self.config["ram_reserve_gb"]
                if need > available and not operation.get("override_fit"):
                    self._update(operation, state="blocked", reason="wont_fit: needs %.1f GB, %.1f GB available" %
                                 (need, available))
                    return
                self._update(operation, state="pulling", progress={"completed": 0, "total": 0,
                                                                    "status": "pulling manifest"})
                if not self._pull(operation):
                    return
                managed = self._managed()
                managed.add(operation["ref"])
                self._save_managed(managed)
            if operation.get("derived") and operation["derived"] not in names:
                self._update(operation, state="configuring")
                engine_params = {key: value for key, value in operation.get("params", {}).items()
                                 if key in ("num_ctx", "temperature", "top_p", "seed")}
                self._request("POST", "/api/create", {"model": operation["derived"], "from": operation["ref"],
                                                        "parameters": engine_params, "stream": False}, timeout=3600)
                managed = self._managed()
                managed.add(operation["derived"])
                self._save_managed(managed)
            self._update(operation, state="verifying")
            params = operation.get("params", {})
            chat = {"model": target, "messages": [{"role": "user", "content": "Reply with the word ready."}],
                    "stream": False, "options": {"num_predict": 256}}
            if "think" in params:
                chat["think"] = params["think"]
            reply = self._request("POST", "/api/chat", chat, timeout=900)
            message = reply.get("message") or {}
            # Reasoning models may spend the whole budget thinking; any output proves the model loads and runs.
            if not str(message.get("content") or message.get("thinking") or "").strip():
                raise RuntimeError("smoke test returned an empty reply")
            loaded = self._request("GET", "/api/ps").get("models", [])
            loaded_size = next(((item.get("size") or 0) / 1e9 for item in loaded
                                if isinstance(item, dict) and item.get("name") == target), None)
            self._request("POST", "/api/generate", {"model": target, "keep_alive": 0, "stream": False})
            self._update(operation, state="ready", loaded_gb=loaded_size,
                         progress={"completed": 1, "total": 1, "status": "ready"})
        except Exception as exc:
            self._update(operation, state="failed", reason=str(exc)[:1000])

    def _remove(self, operation):
        try:
            self._update(operation, state="checking")
            present = {item.get("name") for item in self._tags()}
            targets = [name for name in (operation.get("derived"), operation["ref"]) if name and name in present]
            for name in targets:
                self._request("DELETE", "/api/delete", {"model": name})
            remaining = {item.get("name") for item in self._tags()}
            if any(name in remaining for name in targets):
                raise RuntimeError("model still present after delete")
            managed = self._managed()
            managed.difference_update(targets)
            self._save_managed(managed)
            self._update(operation, state="removed", progress={"completed": 1, "total": 1, "status": "removed"})
        except Exception as exc:
            self._update(operation, state="failed", reason=str(exc)[:1000])


class HttpError(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def system_power():
    """Return portable best-effort battery state; failures deliberately become unknown."""
    fake = os.environ.get("FLEET_FAKE_POWER")
    if fake is not None:
        try:
            value = json.loads(fake)
            if isinstance(value, dict):
                return {"on_battery": value.get("on_battery"), "battery_pct": value.get("battery_pct")}
        except ValueError:
            pass
    try:
        if sys.platform == "darwin":
            output = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=3).stdout
            match = re.search(r"(\d+)%", output)
            source = output.splitlines()[0].lower() if output else ""
            return {"on_battery": (True if "battery power" in source else
                                    False if "ac power" in source else None),
                    "battery_pct": min(100, max(0, int(match.group(1)))) if match else None}
        if sys.platform.startswith("linux"):
            batteries = []
            for directory in glob.glob("/sys/class/power_supply/*"):
                base = Path(directory)
                if (base / "type").read_text(errors="ignore").strip().lower() != "battery":
                    continue
                capacity = int((base / "capacity").read_text().strip())
                status = (base / "status").read_text(errors="ignore").strip().lower()
                batteries.append((capacity, status))
            if batteries:
                pct = round(sum(item[0] for item in batteries) / len(batteries))
                return {"on_battery": any(item[1] == "discharging" for item in batteries),
                        "battery_pct": min(100, max(0, pct))}
        if sys.platform == "win32":
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                            ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                            ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]
            state = Status()
            if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(state)):
                return {"on_battery": None if state.ACLineStatus == 255 else state.ACLineStatus == 0,
                        "battery_pct": None if state.BatteryLifePercent == 255 else int(state.BatteryLifePercent)}
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return {"on_battery": None, "battery_pct": None}


EVAL_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
EVAL_CHAT_KEYS = {"model", "messages", "stream", "keep_alive", "think", "options", "format", "logprobs"}


def ollama_relay(ollama_url, body, urlopen=None):
    """Controller evals reach the node's loopback Ollama through the runner (docs/SPEC-networking.md 4: raw engine ports
    are never exposed). Only four fixed paths, no streaming (that applies to this eval relay only; LiteLLM chat,
    streaming included, uses the /v1/chat/completions relay route), a validated model and a loopback engine URL."""
    path = body.get("path")
    payload = body.get("body")
    if path not in ("/api/chat", "/api/ps", "/api/generate", "/api/tags"):
        raise HttpError(400, "engine path not allowed")
    try:
        base = loopback_base_url(ollama_url)
    except ValueError as exc:
        raise HttpError(502, str(exc))
    if path in ("/api/ps", "/api/tags"):
        payload, method = None, "GET"
    else:
        method = "POST"
        if not isinstance(payload, dict) or not isinstance(payload.get("model"), str) or not EVAL_MODEL.fullmatch(payload["model"]):
            raise HttpError(400, "a valid model is required")
        if path == "/api/chat":
            if set(payload) - EVAL_CHAT_KEYS or payload.get("stream") is not False or not isinstance(payload.get("messages"), list):
                raise HttpError(400, "chat request not allowed")
        elif set(payload) - {"model", "keep_alive"} or payload.get("keep_alive") != 0:
            raise HttpError(400, "only an unload (keep_alive 0) is allowed")
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with (urlopen or loopback_urlopen)(request, timeout=900) as response:
            raw = response.read()
        return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raise HttpError(502, "engine returned HTTP %s" % exc.code)
    except (OSError, ValueError, urllib.error.URLError) as exc:
        raise HttpError(502, "engine unreachable: %s" % exc.__class__.__name__)


RELAY_MAX_BODY = 8 * 1024 * 1024
RELAY_MAX_INFLIGHT = 2
RELAY_TAGS_TTL = 30.0
RELAY_KEYS = ("model", "messages", "temperature", "top_p", "max_tokens", "max_completion_tokens", "stop", "seed", "stream",
              "stream_options", "response_format", "tools", "tool_choice", "parallel_tool_calls", "frequency_penalty",
              "presence_penalty", "n", "user")
RELAY_PATH = "/v1/chat/completions"
_RELAY_LOCK = threading.Lock()


def relay_token(token):
    """The credential LiteLLM holds for this node (docs/SPEC-relay-routing.md 1): HMAC of the runner token. It opens the
    relay route only, and the runner token can't be recovered from it."""
    return hmac.new(str(token).encode("utf-8"), b"relay-chat-v1", hashlib.sha256).hexdigest()


def relay_installed(manager, base, refresh=False):
    """Installed model names from the loopback Ollama /api/tags, cached for 30 s on the manager."""
    with _RELAY_LOCK:
        cached = getattr(manager, "_relay_tags", None)
        if cached and not refresh and time.time() - cached[0] < RELAY_TAGS_TTL:
            return cached[1]
    request = urllib.request.Request(base + "/api/tags", method="GET")
    try:
        with loopback_urlopen(request, timeout=10) as response:
            data = json.loads(response.read() or b"{}")
    except (OSError, ValueError, urllib.error.URLError) as exc:
        raise HttpError(502, "engine unreachable: %s" % exc.__class__.__name__)
    items = data.get("models") if isinstance(data, dict) else None
    names = {item.get("name") for item in (items or []) if isinstance(item, dict)}
    names = {name for name in names if isinstance(name, str)}
    with _RELAY_LOCK:
        manager._relay_tags = (time.time(), names)
    return names


def relay_prepare(manager, payload):
    """Validate a relay chat body and return (url, forwarded body bytes, stream). Raises HttpError."""
    try:
        base = loopback_base_url(manager.ollama_url)
    except ValueError as exc:
        raise HttpError(502, str(exc))
    model = payload.get("model")
    if not isinstance(model, str) or not EVAL_MODEL.fullmatch(model):
        raise HttpError(400, "a valid model is required")
    def present(names):
        # Ollama lists every model with a tag; an untagged name resolves to :latest. The name is forwarded as sent.
        return model in names or (":" not in model and model + ":latest" in names)
    if not present(relay_installed(manager, base)) and not present(relay_installed(manager, base, refresh=True)):
        raise HttpError(400, "model not installed")
    if not isinstance(payload.get("messages"), list):
        raise HttpError(400, "messages must be a list")
    if "stream" in payload and not isinstance(payload["stream"], bool):
        raise HttpError(400, "stream must be a boolean")
    forwarded = {key: payload[key] for key in RELAY_KEYS if key in payload}
    return base + RELAY_PATH, json.dumps(forwarded).encode("utf-8"), payload.get("stream") is True


DMR_CHAT_KEYS = {"model", "messages", "temperature", "seed", "max_tokens", "response_format", "stream"}


def dmr_relay(dmr_url, body, urlopen=None):
    """Controller evals reach the node's loopback Docker Model Runner through the runner. Only /chat/completions (POST)
    and /models (GET), no streaming, a validated model and a loopback engine URL."""
    path = body.get("path")
    payload = body.get("body")
    if path not in ("/chat/completions", "/models"):
        raise HttpError(400, "engine path not allowed")
    try:
        base = loopback_base_url(dmr_url)
    except ValueError as exc:
        raise HttpError(502, str(exc))
    if path == "/models":
        payload, method = None, "GET"
    else:
        method = "POST"
        if not isinstance(payload, dict) or not isinstance(payload.get("model"), str) or not EVAL_MODEL.fullmatch(payload["model"]):
            raise HttpError(400, "a valid model is required")
        if set(payload) - DMR_CHAT_KEYS or payload.get("stream") is not False or not isinstance(payload.get("messages"), list):
            raise HttpError(400, "chat request not allowed")
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with (urlopen or loopback_urlopen)(request, timeout=900) as response:
            raw = response.read()
        return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raise HttpError(502, "engine returned HTTP %s" % exc.code)
    except (OSError, ValueError, urllib.error.URLError) as exc:
        raise HttpError(502, "engine unreachable: %s" % exc.__class__.__name__)


class Handler(BaseHTTPRequestHandler):
    server_version = "FleetRunner/2"

    def log_message(self, fmt, *args):
        # Deliberately avoid standard request logging: POST bodies contain prompts.
        return

    @property
    def manager(self):
        return self.server.manager

    def _send(self, status, value):
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self):
        token = self.server.runner_token
        supplied = self.headers.get("X-Runner-Token", "")
        return bool(token and hmac.compare_digest(token, supplied))

    def _body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise HttpError(400, "invalid content length")
        if length > 1024 * 1024:
            raise HttpError(413, "request body too large")
        try:
            value = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, UnicodeDecodeError):
            raise HttpError(400, "invalid JSON")
        if not isinstance(value, dict):
            raise HttpError(400, "JSON body must be an object")
        return value

    def _route(self, method):
        parsed = urlparse(self.path)
        parts = [item for item in parsed.path.split("/") if item]
        if method == "GET" and parts == ["health"]:
            return health_report(self.manager)
        if method == "GET" and parts == ["engines"]:
            return self.manager.engine_catalog(refresh=True)
        if method == "GET" and parts == ["posture"]:
            return posture_of(self.manager)
        if method == "POST" and parts == ["posture", "check"]:
            self._body()
            collector = getattr(self.manager, "posture", None)
            return collector.check_now() if collector else posture_unknown("posture collector not running")
        if method == "POST" and parts == ["engines", "ollama", "request"]:
            return ollama_relay(self.manager.ollama_url, self._body())
        if method == "POST" and parts == ["engines", "dmr", "request"]:
            adapter = self.manager.engine_adapters.get("dmr")
            if adapter is None:
                raise HttpError(503, "dmr engine not configured")
            return dmr_relay(adapter.base_url, self._body())
        if method == "GET" and parts == ["models"]:
            return self.manager.model_manager.listing()
        if method == "GET" and parts == ["operations"]:
            return self.manager.model_manager.all()
        if method == "GET" and len(parts) == 2 and parts[0] == "operations":
            return self.manager.model_manager.get(parts[1])
        if method == "POST" and parts == ["models", "ensure"]:
            return self.manager.model_manager.create("ensure", self._body())
        if method == "POST" and parts == ["models", "remove"]:
            return self.manager.model_manager.create("remove", self._body())
        if method == "POST" and len(parts) == 3 and parts[0] == "operations" and parts[2] == "cancel":
            self._body()
            return self.manager.model_manager.cancel(parts[1])
        if method == "POST" and parts == ["services", "restart"]:
            return restart_service(self._body().get("service"), self.manager)
        if method == "GET" and parts == ["jobs"]:
            return self.manager.list_public()
        if method == "POST" and parts == ["jobs"]:
            return self.manager.create(self._body())
        if len(parts) >= 2 and parts[0] == "jobs":
            job = self.manager.get(parts[1])
            if method == "GET" and len(parts) == 2:
                return self.manager.public(job)
            if method == "GET" and len(parts) == 3 and parts[2] == "log":
                try:
                    offset = int(parse_qs(parsed.query).get("offset", ["0"])[0])
                except ValueError:
                    raise HttpError(400, "invalid offset")
                return self.manager.log(job, offset)
            if method == "GET" and len(parts) == 3 and parts[2] == "commits":
                return self.manager.commits(job)
            if method == "GET" and len(parts) == 3 and parts[2] == "diff":
                return self.manager.diff(job, since=parse_qs(parsed.query).get("since", [None])[0])
            if method == "POST" and len(parts) == 3 and parts[2] == "tree":
                return self.manager.tree(job)
            if method == "POST" and len(parts) == 3 and parts[2] == "message":
                return self.manager.message(job, self._body())
            if method == "POST" and len(parts) == 3 and parts[2] == "cancel":
                return self.manager.cancel(job)
            if method == "POST" and len(parts) == 3 and parts[2] == "cleanup":
                return self.manager.cleanup(job)
            if method == "POST" and len(parts) == 3 and parts[2] == "checkpoint":
                return self.manager.checkpoint(job, self._body())
        raise HttpError(404, "not found")

    def _relay_authorized(self):
        supplied = self.headers.get("Authorization", "")
        token = self.server.runner_token
        if not token or not supplied.startswith("Bearer "):
            return False
        return hmac.compare_digest(relay_token(token), supplied[7:].strip())

    def _relay_frame(self):
        """The request body length from headers alone, before any body byte is read. Exactly one Content-Length, a
        non-negative decimal within the cap, no Transfer-Encoding. Any framing error closes the connection."""
        try:
            if self.headers.get("Transfer-Encoding") is not None:
                raise HttpError(400, "transfer-encoding is not supported")
            values = self.headers.get_all("Content-Length") or []
            if not values:
                raise HttpError(411, "content length required")
            if len(values) != 1 or not re.fullmatch(r"[0-9]{1,12}", values[0].strip()):
                raise HttpError(400, "invalid content length")
            length = int(values[0])
            if length > RELAY_MAX_BODY:
                raise HttpError(413, "request body too large")
        except HttpError:
            self.close_connection = True
            raise
        return length

    def _relay_body(self, length):
        try:
            value = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, UnicodeDecodeError):
            raise HttpError(400, "invalid JSON")
        if not isinstance(value, dict):
            raise HttpError(400, "JSON body must be an object")
        return value

    def _relay_busy(self):
        data = json.dumps({"error": {"message": "relay busy", "type": "rate_limit_error",
                                     "code": "rate_limit_exceeded"}}).encode("utf-8")
        self.send_response(429)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Retry-After", "2")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _relay(self):
        """POST /v1/chat/completions for LiteLLM (docs/SPEC-relay-routing.md 2). Never logs prompts or outputs."""
        length = self._relay_frame()
        with _RELAY_LOCK:  # the slot is taken before the body is read or any engine call is made
            busy = getattr(self.server, "relay_inflight", 0) >= RELAY_MAX_INFLIGHT
            if not busy:
                self.server.relay_inflight = getattr(self.server, "relay_inflight", 0) + 1
        if busy:
            self.close_connection = True  # the body was not read
            self._relay_busy()
            return
        try:
            payload = self._relay_body(length)
            stripped = sorted(str(key)[:64] for key in payload if key not in RELAY_KEYS)[:20]
            model = payload.get("model")
            self.manager.audit("relay_chat", {"model": model[:128] if isinstance(model, str) else None,
                                              "remote_ip": getattr(self.manager.request_context, "remote", ""),
                                              "stream": payload.get("stream") is True, "stripped_keys": stripped})
            url, data, stream = relay_prepare(self.manager, payload)
            request = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/json"})
            try:
                upstream = loopback_urlopen(request, timeout=600)
            except urllib.error.HTTPError as exc:
                raise HttpError(502, "engine returned HTTP %s" % exc.code)
            except (OSError, ValueError, urllib.error.URLError) as exc:
                raise HttpError(502, "engine unreachable: %s" % exc.__class__.__name__)
            with upstream:
                if not stream:
                    try:
                        raw = upstream.read()
                        value = json.loads(raw) if raw else {}
                    except (OSError, ValueError) as exc:
                        raise HttpError(502, "engine unreachable: %s" % exc.__class__.__name__)
                    self._send(200, value)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                while True:
                    try:
                        chunk = upstream.readline()
                    except OSError:
                        return  # mid-stream error: close with nothing appended
                    if not chunk:
                        return
                    try:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    except OSError:
                        return  # the client left: leaving `with` closes the upstream so Ollama stops
        finally:
            with _RELAY_LOCK:
                self.server.relay_inflight -= 1

    def _handle(self, method):
        try:
            self.manager.request_context.remote = self.client_address[0]
        except (AttributeError, IndexError, TypeError):
            self.manager.request_context.remote = ""
        if method == "POST" and urlparse(self.path).path == RELAY_PATH:
            # The relay route takes the relay-scoped token only (not the runner token), and no other route takes it.
            if not self._relay_authorized():
                self.manager.audit("auth_failed", "invalid relay token")
                self._send(401, {"detail": "invalid relay token"})
                return
            try:
                self._relay()
            except HttpError as exc:
                self._send(exc.status, {"detail": exc.detail})
            except Exception:
                self._send(500, {"detail": "internal server error"})
            return
        if not self._authorized():
            self.manager.audit("auth_failed", "invalid runner token")
            self._send(401, {"detail": "invalid runner token"})
            return
        # The controller tells us our node id, for signed heartbeats. Only from a token-checked request (12.1).
        node_id = self.headers.get("X-Fleet-Node-Id")
        if node_id and NODE_ID.fullmatch(node_id):
            self.manager.node_id = node_id
        try:
            self._send(200, self._route(method))
        except HttpError as exc:
            self._send(exc.status, {"detail": exc.detail})
        except Exception:
            self._send(500, {"detail": "internal server error"})

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")


MIN_GIT = (2, 32)  # GIT_CONFIG_GLOBAL is honoured from 2.32 (GIT_CONFIG_COUNT from 2.31)
PUSH_ENV_DROP = ("SSH_AUTH_SOCK", "GIT_ASKPASS", "SSH_ASKPASS", "GIT_SSH_COMMAND", "GIT_SSH", "GIT_CONFIG_SYSTEM")
_GIT_CHECK = []  # [(ok, detail)] once decided; JobManager.__init__ decides it at startup, not at launch


def git_version_check():
    """(ok, detail): git is present and at least 2.32, else the no-push config would be ignored (fail closed)."""
    if _GIT_CHECK:
        return _GIT_CHECK[0]
    try:
        done = subprocess.run(["git", "--version"], capture_output=True, text=True, timeout=5)
        match = re.search(r"(\d+)\.(\d+)", done.stdout or "")
        if done.returncode != 0 or not match:
            result = (False, "cannot read the git version")
        else:
            found = (int(match.group(1)), int(match.group(2)))
            result = (found >= MIN_GIT, "git %d.%d" % found if found >= MIN_GIT else
                      "git %d.%d is older than %d.%d" % (found + MIN_GIT))
    except Exception as exc:  # no git at all
        result = (False, "git not usable: %s" % error_line(exc))
    _GIT_CHECK.append(result)
    return result


def no_push_config_path():
    return Path(os.environ.get("FLEET_DIR", str(Path.home() / ".ai-fleet"))).expanduser() / "worker.gitconfig"


def owner_global_gitconfig():
    """The owner's own global git config, if any: GIT_CONFIG_GLOBAL as the runner got it, else the usual places."""
    own = os.environ.get("GIT_CONFIG_GLOBAL")
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    for candidate in ([own] if own else []) + [str(Path.home() / ".gitconfig"), str(Path(xdg) / "git" / "config")]:
        if candidate and os.path.isfile(candidate) and Path(candidate) != no_push_config_path():
            return candidate
    return None


def sanitized_owner_config(owner):
    """The owner's global config as text with everything that can undo no-push removed: `insteadOf` and
    `pushInsteadOf` lines (a longer prefix beats our empty catch-all in git's longest-match rule, and an earlier
    equal one wins the tie, so they can't just be overridden) and nested include sections. Everything else (name,
    email, aliases, core settings) is kept. Read as text, no git call at launch. None if unreadable."""
    try:
        lines = Path(owner).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    out, skipping = [], False
    for line in lines:
        header = re.match(r"\s*\[\s*([A-Za-z0-9.-]+)", line)
        if header:
            skipping = header.group(1).lower() in ("include", "includeif")
        if skipping or re.match(r"\s*(push)?insteadof\s*=", line, re.I):
            continue
        out.append(line)
    return "\n".join(out) + "\n"


def ensure_no_push_config():
    """The fleet-owned git config every worker uses (GIT_CONFIG_GLOBAL). Order matters, later lines win: a fallback
    identity, then an [include] of a sanitized copy of the owner's global config (name, email, aliases keep working; see
    sanitized_owner_config for what is removed), then the
    fleet's credential reset and a catch-all `pushInsteadOf` with an EMPTY prefix (matches every URL, verified
    against git 2.47 for ssh, https, git+ssh, user@host:path, host:path and relative paths) rewriting pushes to a
    scheme git can't speak."""
    lines = ["[user]", "\tname = fleet worker", "\temail = fleet-worker@localhost"]
    owner = owner_global_gitconfig()
    owner_copy = None
    if owner:
        owner_copy = sanitized_owner_config(owner)
        if owner_copy is not None:
            lines += ["[include]", "\tpath = " + str(no_push_config_path().with_name("worker.owner.gitconfig")).replace("\\", "/")]
    lines += ["[credential]", "\thelper =", '[url "fleet-no-push://"]', "\tpushInsteadOf ="]
    text = "\n".join(lines) + "\n"
    path = no_push_config_path()
    try:
        for target, body in ((path.with_name("worker.owner.gitconfig"), owner_copy), (path, text)):
            if body is None:
                continue
            if not target.exists() or target.read_text(encoding="utf-8") != body:
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(".tmp")
                tmp.write_text(body, encoding="utf-8")
                os.replace(tmp, target)
    except OSError:
        return None
    return path


def no_push_env(env):
    """Enforce no-push below the agent, for every agent and mode (Claude deny rules are only a second layer):
    no push credentials in the environment, git reads the fleet's config instead of the user's, and the same two
    rules are also set as command-line config (GIT_CONFIG_COUNT), which outranks a repo-local .git/config.
    Best effort at the git level: see docs/SPEC-capacity-placement.md 3a (No-push)."""
    ok, detail = git_version_check()
    if not ok:  # fail closed: an old git would ignore GIT_CONFIG_GLOBAL and a worker could push
        raise RuntimeError("%s; refusing to launch a worker (needs git %d.%d or newer)" % (detail, *MIN_GIT))
    env = dict(env)
    for key in PUSH_ENV_DROP:
        env.pop(key, None)
    path = ensure_no_push_config()
    if path is None:  # fail closed: without the config a worker could push, so it must not launch
        raise RuntimeError("cannot write the worker git config %s; refusing to launch a worker" % no_push_config_path())
    env["GIT_CONFIG_GLOBAL"] = str(path)
    env["GIT_CONFIG_NOSYSTEM"] = "1"  # system gitconfig credential helpers (osxkeychain, manager) stay out
    try:
        count = int(env.get("GIT_CONFIG_COUNT") or 0)
    except ValueError:
        count = 0
    for offset, (key, value) in enumerate((("credential.helper", ""), ("url.fleet-no-push://.pushInsteadOf", ""))):
        env["GIT_CONFIG_KEY_%d" % (count + offset)] = key
        env["GIT_CONFIG_VALUE_%d" % (count + offset)] = value
    env["GIT_CONFIG_COUNT"] = str(count + 2)
    return env


SERVICE_NAMES = ("runner", "ollama")  # claude-mem is not here: nothing installs or reports it yet
LINUX_UNITS = {"runner": "ai-fleet-runner.service", "ollama": "ollama"}  # the system units onboard.sh installs


def service_restart_command(service, platform=None, uid=None):
    """Argv for the node's service manager. macOS: launchctl kickstart (labels local.ai-fleet.<name>, as onboard.sh
    writes them). Linux: `sudo -n systemctl restart <unit>`: onboarding installs system units, and a narrow sudoers
    rule (onboard.sh) allows exactly these argv. Anything else (Windows) is refused."""
    platform = platform or sys.platform
    uid = os.getuid() if (uid is None and hasattr(os, "getuid")) else uid
    if platform == "darwin":
        return ["launchctl", "kickstart", "-k", "gui/%d/local.ai-fleet.%s" % (uid, service)]
    if platform.startswith("linux"):
        return ["sudo", "-n", "systemctl", "restart", LINUX_UNITS[service]]
    raise HttpError(501, "service restart is not supported on this platform (%s)" % platform)


def restart_service(service, manager=None):
    """POST /services/restart (same runner token as every other call). Only a fixed list of services."""
    if service not in SERVICE_NAMES:
        raise HttpError(400, "unknown service")
    argv = service_restart_command(service)
    if manager is not None:
        manager.audit("service_restart", service)
    if service == "runner":  # restarting ourselves kills this request: let the reply go first
        if argv[0] == "sudo":  # the detached command's exit is never seen, so check the sudoers rule first
            try:
                allowed = subprocess.run(["sudo", "-n", "-l"] + argv[2:], capture_output=True, timeout=10).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                allowed = False
            if not allowed:
                raise HttpError(502, "restart not permitted: sudoers rule for the runner unit is missing")
        argv = ["sh", "-c", "sleep 1; exec \"$@\"", "sh"] + argv
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return {"ok": True, "service": service, "scheduled": True}
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HttpError(502, "restart failed: %s" % error_line(exc))
    if done.returncode != 0:
        raise HttpError(502, "restart failed: exit %d" % done.returncode)
    return {"ok": True, "service": service}


def posture_of(manager):
    collector = getattr(manager, "posture", None)
    return collector.snapshot() if collector else posture_unknown("posture collector not running")


def health_report(manager):
    """/health, also the body of a heartbeat. Metrics and Ollama come from the metrics thread's cache when it runs,
    so no slow command or probe sits on this path (docs/SPEC-live-monitor.md 4.1)."""
    metrics = manager.metrics.snapshot() if getattr(manager, "metrics", None) else None
    ollama_up = (metrics.get("ollama") or {}).get("up") if metrics else None
    agents = find_agents(manager.ollama_url, ollama_up=ollama_up)
    engine_health = (manager.engine_catalog(refresh=False)
                     if callable(getattr(manager, "engine_catalog", None)) else {})
    manager.agents = agents
    running = 0
    active_dmr = set()
    for job in list(manager.jobs.values()):  # a snapshot: jobs are added from request threads
        try:
            manager.refresh(job)
        except Exception as exc:  # one odd job must not take /health or the heartbeat down
            manager.audit("refresh_failed", "%s: %s" % (job.get("id"), error_line(exc)))
        running += job.get("state") == "running"
        if job.get("state") == "running" and job.get("engine") == "dmr" and isinstance(job.get("model"), str):
            active_dmr.add(job["model"])
    for item in engine_health.get("dmr", {}).get("models") or []:
        if item.get("reference") in active_dmr:
            item.update(warm=True, warm_source="active_runner_job")
    power = system_power()
    power["min_battery_pct"] = manager.min_battery_pct
    power["ok"] = not (power["on_battery"] is True and power["battery_pct"] is not None
                       and power["battery_pct"] < manager.min_battery_pct)
    report = {"ok": True, "version": VERSION, "digest": RUNNER_DIGEST,
              "power": power, "max_mode": manager.max_mode,
              "agents": agents, "running": running, "jobs": manager.jobs_report(),
              "gate_profiles": sorted(manager.gate_profiles),
              "allow_raw_gates": manager.allow_raw_gates,
              "allowed_roots": manager.allowed_roots,
              "max_jobs": manager.max_jobs,
              "models": manager.models_config,
              "policy": True, "network": manager.network,
              "budget": manager.budget_support(), "kinds": manager.supported_kinds(), **manager.profiles(),
              "profiles": manager.profile_report(), "checkpoint": True,
              "default_models": manager.default_models(),
              "codex_rate_limits": (manager.codex_rate_limits_cached()
                                    if callable(getattr(manager, "codex_rate_limits_cached", None)) else None),
              "capacity": (manager.capacity_cached() if callable(getattr(manager, "capacity_cached", None)) else None),
              "engines": engine_health,
              "firewall": posture_of(manager),
              "inventory": {"hardware": {"ram_gb": round(metrics["mem_total_gb"]) if metrics and metrics.get("mem_total_gb") else None,
                                         "cores": os.cpu_count()}},
              # pushes heartbeats (informational: the controller trusts only heartbeats it accepted)
              "heartbeat": bool(getattr(manager, "controller_url", None)),
              "relay_chat": True}
    if metrics is not None:
        report["metrics"] = metrics
        report["age_s"] = metrics.get("age_s")
    return report


class RunnerServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def ollama_worker(request_path):
    request_data = read_json(request_path, {})
    messages = []
    if request_data.get("instructions"):
        messages.append({"role": "system", "content": request_data["instructions"]})
    messages.append({"role": "user", "content": request_data.get("prompt", "")})
    payload = json.dumps({
        "model": request_data.get("model"),
        "messages": messages,
        "stream": False,
        "keep_alive": request_data.get("keep_alive", "30m"),
    }).encode("utf-8")
    request = urllib.request.Request(
        request_data.get("url", "").rstrip("/") + "/api/chat", data=payload,
        headers={"Content-Type": "application/json"}, method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=900) as response:
            body = json.load(response)
        text = (body.get("message") or {}).get("content", "")
        print(json.dumps({"type": "ollama.result", "text": text}), flush=True)
        return 0
    except Exception as exc:
        print(json.dumps({"type": "error", "message": str(exc)}), flush=True)
        return 1


def openai_worker(request_path):
    request_data = read_json(request_path, {})
    messages = []
    if request_data.get("instructions"):
        messages.append({"role": "system", "content": request_data["instructions"]})
    messages.append({"role": "user", "content": request_data.get("prompt", "")})
    payload = json.dumps({"model": request_data.get("model"), "messages": messages,
                          "stream": False}).encode("utf-8")
    try:
        base = loopback_base_url(request_data.get("url", ""))
        request = urllib.request.Request(base + "/chat/completions",
                                         data=payload, headers={"Content-Type": "application/json"}, method="POST")
        with loopback_urlopen(request, timeout=900) as response:
            body = json.load(response)
        choices = body.get("choices") if isinstance(body, dict) else None
        text = ((choices[0].get("message") or {}).get("content")
                if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None)
        if not isinstance(text, str):
            raise ValueError("OpenAI-compatible response has no message content")
        print(json.dumps({"type": "ollama.result", "text": text}), flush=True)
        return 0
    except Exception as exc:
        print(json.dumps({"type": "error", "message": str(exc)}), flush=True)
        return 1


def parse_bind(value):
    host, separator, port = value.rpartition(":")
    if not separator:
        raise ValueError("RUNNER_BIND must be host:port")
    return host, int(port)


def runner_token(fleet_dir):
    configured = os.environ.get("RUNNER_TOKEN")
    if configured:
        return configured
    path = Path(fleet_dir).expanduser() / "runner.token"
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError:
        token = ""
    if not token:
        token = secrets.token_urlsafe(32)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            # O_EXCL: if another runner created it first, use that token instead of overwriting it.
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            for _ in range(50):
                token = path.read_text(encoding="utf-8").strip()
                if token:
                    break
                time.sleep(0.02)
            if not token:
                raise SystemExit("runner.token exists but is empty; delete it and restart the runner")
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(token + "\n")
            print("Runner token generated; register this node's runner token on the master.", file=sys.stderr)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return token


GATE_RECOVERY_SECONDS = 60


def start_gate_recovery(manager, interval=GATE_RECOVERY_SECONDS, stop=None):
    """Every `interval` seconds restart or settle a gate that lost its thread (C10c)."""
    def loop():
        while not (stop and stop.is_set()):
            if stop:
                if stop.wait(interval):
                    return
            else:
                time.sleep(interval)
            try:
                manager.recover_gates()
            except Exception as exc:  # the next round tries again
                manager.audit("gate_recovery_failed", error_line(exc))
    thread = threading.Thread(target=loop, name="gate-recovery", daemon=True)
    thread.start()
    return thread


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--ollama-worker":
        return ollama_worker(sys.argv[2])
    if len(sys.argv) == 3 and sys.argv[1] == "--openai-worker":
        return openai_worker(sys.argv[2])
    fleet_dir = os.environ.get("FLEET_DIR", str(Path.home() / ".ai-fleet"))
    ollama_url = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
    address = parse_bind(os.environ.get("RUNNER_BIND", "127.0.0.1:11436"))
    server = RunnerServer(address, Handler)
    server.manager = JobManager(fleet_dir, ollama_url)
    server.runner_token = runner_token(fleet_dir)
    start_gate_recovery(server.manager)
    server.manager.metrics = MetricsCollector(server.manager.root, ollama_url).start()
    EngineCollector(server.manager).start()
    try:
        engine_port = urlparse(ollama_url).port
    except ValueError:  # a malformed OLLAMA_URL must not stop startup; the default ports stay watched
        engine_port = None
    ports = tuple(sorted(set(ENGINE_PORTS) | ({engine_port} if engine_port else set())))
    server.manager.posture = PostureCollector(runner_port=address[1], engine_ports=ports).start()
    Heartbeat(server.manager, server.runner_token, lambda: health_report(server.manager)).start()

    def stop(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, stop)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
# <<< runner.py
RUNNER_PY
  chmod 700 "$FLEET_DIR/runner.py"
}

configure_runner_policy() {
  local cfg="$FLEET_DIR/runner.json" root has_roots=0 policy_roots_set="$ALLOW_ROOTS_SET"
  if [ -f "$cfg" ]; then
    has_roots="$(python3 - "$cfg" <<'PY'
import json, sys
try:
    value = json.load(open(sys.argv[1], encoding="utf-8"))
    print(1 if isinstance(value, dict) and "allowed_roots" in value else 0)
except (OSError, ValueError):
    print(0)
PY
)"
  fi
  if [ "$ALLOW_ROOTS_SET" = 0 ] && [ "$has_roots" = 0 ] && [ "$YES" = 0 ]; then
    echo "Folders agents may work in (enter one absolute path at a time; blank finishes; no default):"
    while true; do
      tty_read root "Allow root: " || root=""
      [ -n "$root" ] || break
      ALLOW_ROOTS+=("$root")
    done
    policy_roots_set=1
  fi
  [ "$has_roots" = 0 ] && policy_roots_set=1
  FLEET_MASTER_URL="$MASTER" python3 - "$cfg" "$policy_roots_set" "$(ram_gb)" "$REMOTE_MODELS" ${ALLOW_ROOTS[@]+"${ALLOW_ROOTS[@]}"} <<'PY'
import json
import os
import sys

path, roots_set, ram_gb, remote_models, *roots = sys.argv[1:]
small = int(ram_gb or 0) <= 16  # 16 GB machines: one job and one loaded model at a time
try:
    with open(path, encoding="utf-8") as handle:
        config = json.load(handle)
except (OSError, ValueError):
    config = {}
if not isinstance(config, dict):
    config = {}
if roots_set == "1":
    config["allowed_roots"] = [os.path.realpath(os.path.expanduser(item)) for item in roots]
config.setdefault("max_mode", "auto-edit")
if os.environ.get("FLEET_MASTER_URL"):
    # Where this runner pushes its signed heartbeats (docs/SPEC-live-monitor.md 12.1); kept if already set.
    config.setdefault("controller", os.environ["FLEET_MASTER_URL"])
config.setdefault("denied_paths", [])
profiles = config.setdefault("gate_profiles", {})
if not isinstance(profiles, dict):
    profiles = config["gate_profiles"] = {}
profiles.setdefault("pytest", ["python3", "-m", "pytest", "-q"])
profiles.setdefault("unittest", ["python3", "-m", "unittest", "-q"])
config.setdefault("allow_raw_gates", False)
config.setdefault("max_jobs", 1 if small else 2)
config.setdefault("max_job_minutes", 120)
power = config.setdefault("power", {})
if not isinstance(power, dict):
    power = config["power"] = {}
power.setdefault("min_battery_pct", 30)
# Written out so the owner can see the switch; the console may install models only when it is true.
models = config.setdefault("models", {})
if not isinstance(models, dict):
    models = config["models"] = {}
if remote_models == "1":
    models["remote_management"] = True
models.setdefault("remote_management", False)
models.setdefault("max_loaded", 1)
models.setdefault("disk_reserve_gb", 8)
models.setdefault("ram_reserve_gb", 4)
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as handle:
    json.dump(config, handle, indent=2, sort_keys=True)
    handle.write("\n")
os.chmod(tmp, 0o600)
os.replace(tmp, path)
if not config.get("allowed_roots"):
    print("Note: allowed_roots is empty, so repo tasks (Claude/Codex) cannot run here; Ollama tasks still can.")
    print("      Add folders later with --allow-root PATH (re-run) or by editing " + path + ".")
PY
}

# Controller self-heal restarts the runner and Ollama with `sudo -n systemctl restart <unit>` (runner.py). This allows
# exactly those two commands for this user and nothing else. Validated with visudo before it is installed.
install_restart_sudoers() {
  local user="$1" sctl tmp
  sctl="$(command -v systemctl)" || return 0
  tmp="$(mktemp)"
  printf '%s ALL=(root) NOPASSWD: %s restart ai-fleet-runner.service, %s restart ollama\n' "$user" "$sctl" "$sctl" > "$tmp"
  if command -v visudo >/dev/null 2>&1 && visudo -cf "$tmp" >/dev/null 2>&1; then
    $SUDO install -m 0440 -o root -g root "$tmp" /etc/sudoers.d/ai-fleet-restart
  else
    echo "Note: could not validate the sudoers rule, so service self-heal cannot restart services on this node."
  fi
  rm -f "$tmp"
}

install_runner() {
  local ip="$1" py; py="$(command -v python3)"
  write_runner
  configure_runner_policy
  say "Installing the agent runner on $ip:11436 (max mode: $(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["max_mode"])' "$FLEET_DIR/runner.json"))"
  local path_dirs="$HOME/.local/bin:$HOME/.claude/local:$HOME/.npm-global/bin:$HOME/.bun/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
  # Fleet agents get their own Claude Code and Codex profiles (as on the master), so fleet jobs never share
  # or disturb this user's own sessions and logins. Sign each in once (printed at the end).
  local claude_dir="$HOME/.claude-fleet" codex_dir="$HOME/.codex-fleet"
  mkdir -p "$claude_dir" "$codex_dir" && chmod 700 "$claude_dir" "$codex_dir"
  if [ "$OS" = Darwin ]; then
    local la="$HOME/Library/LaunchAgents/local.ai-fleet.runner.plist"
    mkdir -p "$HOME/Library/LaunchAgents"
    write_launchd_plist "$la" "local.ai-fleet.runner" 1 1 "" "" "$FLEET_DIR/runner.log" 6 \
      RUNNER_BIND "$ip:11436" \
      FLEET_DIR "$FLEET_DIR" \
      OLLAMA_URL "http://127.0.0.1:11434" \
      PATH "$path_dirs" \
      CLAUDE_CONFIG_DIR "$claude_dir" \
      CODEX_HOME "$codex_dir" \
      "$py" "$FLEET_DIR/runner.py"
    reload_launch_agent "$la"
  else
    local user runner_exec runner_bind_env runner_fleet_env runner_ollama_env runner_path_env
    local runner_claude_env runner_codex_env
    user="$(id -un)"
    runner_exec="$(systemd_quote exec "$py" "$FLEET_DIR/runner.py")"
    runner_bind_env="$(systemd_quote environment "RUNNER_BIND=$ip:11436")"
    runner_fleet_env="$(systemd_quote environment "FLEET_DIR=$FLEET_DIR")"
    runner_ollama_env="$(systemd_quote environment "OLLAMA_URL=http://127.0.0.1:11434")"
    runner_path_env="$(systemd_quote environment "PATH=$path_dirs")"
    runner_claude_env="$(systemd_quote environment "CLAUDE_CONFIG_DIR=$claude_dir")"
    runner_codex_env="$(systemd_quote environment "CODEX_HOME=$codex_dir")"
    $SUDO tee /etc/systemd/system/ai-fleet-runner.service >/dev/null <<EOF
[Unit]
Description=AI fleet agent runner (tailnet only)
After=tailscaled.service
Wants=tailscaled.service
[Service]
User=$user
Environment=$runner_bind_env
Environment=$runner_fleet_env
Environment=$runner_ollama_env
Environment=$runner_path_env
Environment=$runner_claude_env
Environment=$runner_codex_env
ExecStart=$runner_exec
Restart=always
RestartSec=5
KillMode=process
[Install]
WantedBy=multi-user.target
EOF
    $SUDO systemctl daemon-reload
    $SUDO systemctl enable --now ai-fleet-runner.service
    $SUDO systemctl restart ai-fleet-runner.service
    install_restart_sudoers "$user"
  fi
  echo "Agents run as $(id -un) with this user's logins. To change what they may do, edit $FLEET_DIR/runner.json"
  echo "(allowed_roots, gate_profiles, max_mode and limits) and restart the runner."
  local token_file="$FLEET_DIR/runner.token" token=""
  for _ in $(seq 1 30); do
    [ -s "$token_file" ] && { token="$(tr -d '\r\n' < "$token_file")"; break; }
    sleep 1
  done
  if [ -n "$token" ]; then
    RUNNER_TOKEN_VALUE="$token"
    [ "$ENROLLED" = 1 ] || print_manual_registration
  else
    echo "Runner token was not created yet; check $FLEET_DIR/runner.log and restart the runner."
  fi
}

# The runner reads runner.token at start and only creates one when it is missing, so onboarding can make it
# first (same format, mode 0600, never overwritten) and enroll before this machine is tagged.
ensure_runner_token() {
  python3 - "$FLEET_DIR/runner.token" <<'PY'
import os, secrets, sys
path = sys.argv[1]
try:
    if open(path, encoding="utf-8").read().strip():
        os.chmod(path, 0o600)
        sys.exit(0)
    os.unlink(path)  # empty file: the runner would refuse to start with it
except FileNotFoundError:
    pass
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as handle:
    handle.write(secrets.token_urlsafe(32) + "\n")
PY
}

# POST {code, hostname, runner_token} to the master. Neither secret is ever in a process's argv: the code
# reaches the JSON encoder on its stdin (printf is a builtin), the encoder reads the token from its 0600 file,
# and curl reads the body from stdin.
# Must run while this machine can reach the master's https port. The tailnet policy lets both your own devices
# and tag:llm-node workers reach tag:master:8443, but a machine is tagged only after enrolment succeeds, so a
# failed enrolment leaves it untagged and retryable.
ENROLL_BODY_PY='import json, sys
host, token_file = sys.argv[1:]
code = sys.stdin.readline().strip()
with open(token_file, encoding="utf-8") as handle:
    token = handle.read().strip()
json.dump({"code": code, "hostname": host, "runner_token": token}, sys.stdout)'
enroll_complete() {
  local host body status
  host="$(tailnet_hostname)"
  say "Enrolling $host with $MASTER"
  body="$(mktemp "${TMPDIR:-/tmp}/fleet-enroll.XXXXXX")"
  if ! printf '%s\n' "$ENROLL" | python3 -c "$ENROLL_BODY_PY" "$host" "$FLEET_DIR/runner.token" \
      | curl -sS --max-time 20 -o "$body" -w '%{http_code}' -H 'Content-Type: application/json' \
          --data-binary @- "$MASTER/api/enroll/complete" > "$body.status" 2>"$body.err"; then
    echo "Could not reach $MASTER ($(tr -d '\n' < "$body.err"))."
    echo "Check: Tailscale is signed in here as your own user (not yet tagged), the master runs"
    echo "'tailscale serve --bg --https=8443 http://127.0.0.1:8701', and the --master URL includes :8443."
    rm -f "$body" "$body.status" "$body.err"; return 1
  fi
  status="$(cat "$body.status")"
  case "$status" in
    200) ENROLLED=1; echo "Enrolled as '$host'; it will show as pending in the console." ;;
    403) echo "The master refused the enrollment code (wrong, expired after 30 minutes, or already used). Make a new one in the console (Nodes > Add node)." ;;
    429) echo "Too many failed enrollment attempts from this machine; wait 10 minutes, then use a new code." ;;
    *) echo "Enrollment failed with HTTP $status: $(head -c 300 "$body")" ;;
  esac
  rm -f "$body" "$body.status" "$body.err"
  [ "$ENROLLED" = 1 ]
}

print_manual_registration() {
  local node; node="$(tailnet_hostname)"
  echo "Register this runner's token on the master (once this node shows in the console):"
  echo "  1. here:   cat $FLEET_DIR/runner.token      (secret: copy it, don't paste it into chats or tickets)"
  echo "  2. master: cd ~/ai-fleet && uv run --script master/controller/controller.py runner-token set '$node'"
  echo "             (it asks for the token with input hidden)"
}

# Enrollment did not complete: stop while this machine is still untagged, so a failed enrolment never leaves a
# tag:llm-node machine that the master has not accepted (workers reach :8443 only for heartbeats).
enroll_stop() {
  echo
  if [ "${1:-}" = tagged ]; then
    echo "It is already tagged, so it cannot reach the master to enroll. Either remove tag:llm-node in the"
    echo "Tailscale admin console (Machines > this machine > Edit ACL tags) and retry with a new code, or"
    echo "re-run without --enroll and register the runner token by hand:"
  else
    echo "Stopped before joining the tailnet as tag:llm-node: this machine is not tagged and no services were"
    echo "installed (Tailscale, python3 and $FLEET_DIR/runner.token may exist), so you can retry."
    echo "Retry: make a new code in the console (Nodes > Add node), then run"
    echo "  bash $FLEET_DIR/onboard.sh --enroll --master $MASTER      (it asks for the code, input hidden)"
    echo "Or join without enrollment: re-run without --enroll, then register the runner token by hand:"
  fi
  print_manual_registration
  exit 2
}

# ---------- main ----------
main() {
  resolve_enroll_code  # first: a missing terminal or a bad --enroll-file stops before anything changes
  ensure_fleet_dir
  if [ "$SCAN_ONLY" = 1 ]; then
    find_tailscale
    scan "$(tailnet_ip)"
    return 0
  fi

  say "AI fleet onboarding: $(hostname -s 2>/dev/null || hostname), $OS, $(ram_gb)GB RAM"
  ensure_basics
  install_tailscale
  # Steps that talk to the master go first: once tagged tag:llm-node, the tailnet policy no longer lets this
  # machine reach the master (only the master reaches nodes).
  save_self_copy
  if [ -n "$ENROLL" ]; then
    if [[ "$(tailnet_tags)" == *tag:llm-node* ]]; then
      echo "This machine is already tagged tag:llm-node, so it cannot reach the master to enroll."
      enroll_stop tagged
    elif [ -z "$(tailnet_ip)" ]; then
      echo "Tailscale is not signed in yet, so enrollment cannot reach the master."
      enroll_stop
    fi
    ensure_runner_token
    enroll_complete || enroll_stop
    ENROLL=""  # used; keep it out of the rest of the run
  fi
  # Only reached when enrollment succeeded or was not requested.
  tag_tailscale
  IP="$(tailnet_ip)"
  [ -n "$IP" ] || { echo "No tailnet IP: is Tailscale signed in? (menu bar icon, or 'tailscale up')"; exit 1; }
  configure_ollama "$IP"
  say "Scanning for LLMs, engines and agents"
  scan "$IP"
  install_services "$IP"
  install_runner "$IP"
  unset RUNNER_TOKEN_VALUE

  say "Done"
  echo "This node will show as 'pending' on the console's Nodes page within ~30s. Approve it there, then assign roles."
  if have claude || have codex || [ -d /Applications/Codex.app ] || [ -d /Applications/ChatGPT.app/Contents/Resources/codex-cli ] || [ -d "$HOME/Library/Application Support/Claude/claude-code" ]; then
    echo "Agent CLIs found. Fleet jobs use their own profiles; sign them in once, as this user:"
    echo "  CLAUDE_CONFIG_DIR=$HOME/.claude-fleet claude      (then /login)"
    echo "  CODEX_HOME=$HOME/.codex-fleet codex login"
  fi
  if [ "$OS" = Darwin ] && [ "$(ram_gb)" -le 16 ]; then
    echo "16GB tip (run yourself, resets on reboot): sudo sysctl iogpu.wired_limit_mb=12288"
  fi
  if [ "$OS" = Darwin ]; then
    echo "Keep awake on power: System Settings > Battery > Options > Prevent automatic sleeping when the display is off."
  fi
  return 0
}

# Tests source this file with ONBOARD_SOURCE_ONLY=1 to call single functions.
[ "${ONBOARD_SOURCE_ONLY:-0}" = 1 ] || main

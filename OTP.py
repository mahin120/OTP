#!/usr/bin/env python3
"""
sim_ui_otp_full.py
Termux-ready simulated OTP rotator with simple interactive controls.

Features:
- Rotates fake numbers for configured countries every INTERVAL_SECONDS
- Shows country flag emoji, country name, simulated phone, and simulated OTP
- Interactive commands after each cycle: q, i <sec>, c, s, h
- Logs to sim_ui_otp.log

Purpose: SAFE simulation only.
"""

import asyncio
import random
import signal
import sys
import threading
from datetime import datetime, timezone, timedelta
from collections import deque

# ---------- CONFIG ----------
# (country_name, phone_prefix, local_len, flag_emoji)
ALL_COUNTRIES = [
    ("Bangladesh", "+880", 10, "🇧🇩"),
    ("India", "+91", 10, "🇮🇳"),
    ("United Kingdom", "+44", 10, "🇬🇧"),
    ("Nigeria", "+234", 10, "🇳🇬"),
    ("Unlimited", "+0", 9, "🌐"),
]
# start with all active
ACTIVE_COUNTRIES = [c for c in ALL_COUNTRIES]
INTERVAL_SECONDS = 60
OTP_DIGITS = 5
LOGFILE = "sim_ui_otp.log"
RECENT_LOG_LINES = 200  # keep this many in memory for 's' command
# -----------------------------

running = True
_cmd_queue = asyncio.Queue()
_recent_logs = deque(maxlen=RECENT_LOG_LINES)
_state_lock = threading.Lock()

def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def log_line(text: str):
    line = f"{now_str()}  {text}"
    _recent_logs.append(line)
    with open(LOGFILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def make_fake_number(prefix: str, local_len: int) -> str:
    if prefix == "+0":
        cc = random.randint(10, 999)
        rest = ''.join(str(random.randint(0,9)) for _ in range(local_len))
        return f"+{cc}{rest}"
    else:
        rest = ''.join(str(random.randint(0,9)) for _ in range(local_len))
        return f"{prefix}{rest}"

def generate_otp(digits: int = OTP_DIGITS) -> str:
    low = 10**(digits-1)
    high = 10**digits - 1
    return str(random.randint(low, high))

def pretty_display(country: str, flag: str, phone: str, otp: str, ttl: int):
    header = "="*56
    lines = [
        header,
        f"{now_str()}",
        f"{flag}  Country : {country}",
        f"📱  Number  : {phone}",
        f"🔐  ✅  Your OTP success : {otp}",
        f"⏱  Valid for       : {ttl} seconds",
        header,
    ]
    out = "\n".join(lines)
    print(out)
    log_line(f"{country} | {phone} | OTP:{otp}")

async def cycle_worker():
    idx = 0
    total = lambda: len(ACTIVE_COUNTRIES)
    print("SIM-UI-OTP (full) started. Type 'h' at COMMANDS> for help.")
    log_line("SIM-UI-OTP started.")
    while running:
        with _state_lock:
            if len(ACTIVE_COUNTRIES) == 0:
                print("[!] No active countries selected. Use 'c' to add countries.")
                # wait short while before checking commands
                await asyncio.sleep(1)
                # process any pending commands (non-blocking)
            else:
                country, prefix, local_len, flag = ACTIVE_COUNTRIES[idx % total()]
                phone = make_fake_number(prefix, local_len)
                otp = generate_otp()
                pretty_display(country, flag, phone, otp, INTERVAL_SECONDS)
        # after display, allow user to input commands while waiting
        # we wait in 1-second slices so commands can be processed quickly
        waited = 0
        while waited < INTERVAL_SECONDS and running:
            try:
                # if a command is available within 0.1s, process it
                cmd = _cmd_queue.get_nowait()
                await handle_command(cmd)
                # some commands may change INTERVAL_SECONDS or countries immediately
            except asyncio.QueueEmpty:
                await asyncio.sleep(1)
                waited += 1
        idx += 1
    print("SIM-UI-OTP stopped.")
    log_line("SIM-UI-OTP stopped.")

# ---------- Command handling ----------
async def handle_command(line: str):
    global running, INTERVAL_SECONDS, ACTIVE_COUNTRIES
    if not line:
        return
    parts = line.strip().split()
    cmd = parts[0].lower()
    if cmd == 'q' or cmd == 'quit' or cmd == 'exit':
        print("Stopping...")
        log_line("Command: quit")
        running = False
    elif cmd == 'i' and len(parts) >= 2:
        try:
            n = int(parts[1])
            if n <= 0:
                print("Interval must be > 0 seconds.")
            else:
                INTERVAL_SECONDS = n
                print(f"Interval updated to {INTERVAL_SECONDS} seconds.")
                log_line(f"Command: set interval {INTERVAL_SECONDS}")
        except ValueError:
            print("Invalid number for interval.")
    elif cmd == 's' or cmd == 'show':
        print_recent_logs(20)
        log_line("Command: show logs")
    elif cmd == 'h' or cmd == 'help':
        print_help()
    elif cmd == 'c' or cmd == 'countries':
        # interactive country selection in main thread via special sentinel
        # we enqueue a special token that the input thread will handle
        # instead, here we call a sync function that asks user — but we cannot block asyncio easily.
        # So we put a marker for the input thread to run selection synchronously.
        await prompt_countries_selection()
    else:
        print(f"Unknown command: {line}. Type 'h' for help.")

def print_help():
    print("\nAvailable commands at COMMANDS> prompt:")
    print("  q            : Quit program")
    print("  i <seconds>  : Set interval seconds, e.g. 'i 30'")
    print("  c            : Configure active countries")
    print("  s            : Show recent logs")
    print("  h            : Show this help\n")

def print_recent_logs(n=20):
    print("\n--- Recent logs ---")
    for line in list(_recent_logs)[-n:]:
        print(line)
    print("--- end logs ---\n")

# Because input() blocks, we run an input thread that posts commands into asyncio queue.
def input_thread_main():
    # show initial prompt
    while running:
        try:
            line = input("COMMANDS> ").strip()
        except EOFError:
            # stdin closed
            break
        if not line:
            continue
        # special handling: if command is 'c' we perform interactive selection here (in thread)
        if line.lower().split()[0] in ('c', 'countries'):
            interactive_country_selection()
            # notify event
            asyncio.run_coroutine_threadsafe(_cmd_queue.put(''), asyncio.get_event_loop())
            continue
        # push command into asyncio queue
        try:
            asyncio.run_coroutine_threadsafe(_cmd_queue.put(line), asyncio.get_event_loop())
        except Exception:
            # event loop may be closed; exit thread
            break

def interactive_country_selection():
    global ACTIVE_COUNTRIES
    # runs in input thread (synchronous)
    print("\n--- Country selection ---")
    for idx, c in enumerate(ALL_COUNTRIES, start=1):
        name = c[0]
        active = c in ACTIVE_COUNTRIES
        mark = "[x]" if active else "[ ]"
        print(f"{idx}. {mark} {c[3]}  {name}")
    print("Enter numbers separated by spaces to toggle (e.g. '1 3'), or 'a' for all, 'n' for none, 'q' to cancel.")
    ans = input("Select> ").strip()
    if not ans:
        print("Cancelled country selection.")
        return
    if ans.lower() == 'q':
        print("Cancelled.")
        return
    if ans.lower() == 'a':
        with _state_lock:
            ACTIVE_COUNTRIES = [c for c in ALL_COUNTRIES]
        print("All countries activated.")
        log_line("Countries: all")
        return
    if ans.lower() == 'n':
        with _state_lock:
            ACTIVE_COUNTRIES = []
        print("No active countries.")
        log_line("Countries: none")
        return
    # parse numbers
    parts = ans.split()
    toggles = set()
    for p in parts:
        try:
            i = int(p)
            if 1 <= i <= len(ALL_COUNTRIES):
                toggles.add(i-1)
        except ValueError:
            continue
    if not toggles:
        print("No valid selection made.")
        return
    with _state_lock:
        # toggle selected indices
        for idx in toggles:
            c = ALL_COUNTRIES[idx]
            if c in ACTIVE_COUNTRIES:
                ACTIVE_COUNTRIES.remove(c)
            else:
                ACTIVE_COUNTRIES.append(c)
    print("Updated active countries.")
    log_line(f"Countries updated: {[c[0] for c in ACTIVE_COUNTRIES]}")

# For the 'c' command within asyncio we call this to ensure consistent behavior
async def prompt_countries_selection():
    # push a message to user to use COMMANDS> 'c' (since interactive selection is in input thread)
    print("To configure countries, type 'c' at the COMMANDS> prompt and follow instructions.")
    return

# Setup signal handlers for graceful shutdown
def handle_terminate(signum, frame):
    global running
    running = False

def start_input_thread(loop):
    t = threading.Thread(target=input_thread_main, daemon=True)
    t.start()
    return t

def ensure_logfile():
    try:
        with open(LOGFILE, "a", encoding="utf-8") as f:
            f.write(f"{now_str()}  LOG START\n")
    except Exception as e:
        print("Cannot write to log file:", e)
        sys.exit(1)

def main():
    signal.signal(signal.SIGINT, handle_terminate)
    signal.signal(signal.SIGTERM, handle_terminate)
    ensure_logfile()
    print("=== SIM-UI-OTP FULL ===")
    print(f"Logging to: {LOGFILE}")
    print(f"Default interval: {INTERVAL_SECONDS} seconds")
    print("Active countries:", ", ".join([c[0] for c in ACTIVE_COUNTRIES]))
    print("Type 'h' at COMMANDS> for help\n")

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    # start input thread (it will post commands into loop's queue)
    start_input_thread(loop)
    try:
        loop.run_until_complete(cycle_worker())
    finally:
        loop.close()
        print("Exited.")

if __name__ == "__main__":
    main()
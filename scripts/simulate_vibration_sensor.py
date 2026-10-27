"""SIMULATED vibration sensor for rehearsing Live mode without hardware. It is not real machine data.

Speaks the same line protocol as deploy/sensor/vibration_sensor/vibration_sensor.ino, over TCP. In the dashboard's Live mode enter
`socket://127.0.0.1:7007` as the vibration port; the dashboard then shows a SIMULATED tag.

    python scripts/simulate_vibration_sensor.py                  press Enter to switch the fault on and off
    python scripts/simulate_vibration_sensor.py --fault-at 40 --fault-for 10      timed fault, for unattended runs
"""
import argparse
import math
import random
import socket
import threading
import time

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("--port", type=int, default=7007)
parser.add_argument("--rate", type=int, default=1000, help="samples per second")
parser.add_argument("--fault-at", type=float, help="seconds after start at which the fault begins")
parser.add_argument("--fault-for", type=float, default=10.0)
args = parser.parse_args()

started = time.monotonic()
manual_fault = threading.Event()


def fault_active() -> bool:
    if args.fault_at is not None:
        return args.fault_at <= time.monotonic() - started < args.fault_at + args.fault_for
    return manual_fault.is_set()


def sample(n: int, fault: bool) -> str:
    t = n / args.rate
    z = 0.08 * math.sin(2 * math.pi * 25 * t) + 0.02 * math.sin(2 * math.pi * 50 * t) + random.gauss(0, 0.01)
    if fault:  # bearing-like repeated impacts plus stronger imbalance
        since_impact = (t * 87) % 1 / 87
        z += 0.08 * math.sin(2 * math.pi * 25 * t) + 0.6 * math.exp(-since_impact * 400) * math.sin(2 * math.pi * 310 * since_impact)
    return f"{random.gauss(0, 0.01):.4f},{random.gauss(0, 0.01):.4f},{1.0 + z:.4f}\n"


def serve(client: socket.socket) -> None:
    try:
        begin, sent, next_header = time.monotonic(), 0, 0.0
        while True:
            due = int((time.monotonic() - begin) * args.rate)
            fault = fault_active()
            if time.monotonic() >= next_header:  # repeated, because serial drivers discard what arrives during connect
                client.sendall(f"# simulated\n# rate={args.rate}\n".encode())
                next_header = time.monotonic() + 0.5
            client.sendall("".join(sample(n, fault) for n in range(sent, due)).encode())
            sent = due
            time.sleep(0.02)
    except OSError:
        print("Dashboard disconnected")
    finally:
        client.close()


def keyboard() -> None:
    while True:
        try:
            input()
        except EOFError:
            return
        manual_fault.clear() if manual_fault.is_set() else manual_fault.set()
        print("FAULT ON" if manual_fault.is_set() else "fault off (normal)")


server = socket.create_server(("127.0.0.1", args.port))
print(f"SIMULATED vibration sensor on socket://127.0.0.1:{args.port}. Ctrl+C stops it.")
if args.fault_at is None:
    print("Press Enter to switch the fault on or off.")
    threading.Thread(target=keyboard, daemon=True).start()
server.settimeout(0.5)  # lets Ctrl+C work on Windows
while True:
    try:
        connection, _ = server.accept()
    except TimeoutError:
        continue
    connection.settimeout(None)
    print("Dashboard connected")
    threading.Thread(target=serve, args=(connection,), daemon=True).start()

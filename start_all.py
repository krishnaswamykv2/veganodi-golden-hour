

import argparse
import os
import subprocess
import sys
import time

PYTHON = sys.executable 
IS_WINDOWS = os.name == "nt"


def wait_for_file(path, timeout_s=30, poll_s=0.5):
    """Blocks until `path` exists and has at least one line."""
    print(f"Waiting for {path} to start receiving data...")
    waited = 0.0
    while waited < timeout_s:
        if os.path.exists(path):
            try:
                with open(path, "r") as f:
                    if f.readline().strip():
                        print(f"  -> {path} is live.")
                        return True
            except OSError:
                pass
        time.sleep(poll_s)
        waited += poll_s
    print(f"  -> WARNING: {path} did not receive data within {timeout_s}s. "
          f"Continuing anyway — check your camera source.")
    return False


def wait_for_port(host, port, timeout_s=20, poll_s=0.5):
    """Blocks until something is listening on host:port — used to make sure
    the FastAPI server is actually up before the frontend needs it."""
    import socket
    print(f"Waiting for server on {host}:{port}...")
    waited = 0.0
    while waited < timeout_s:
        try:
            with socket.create_connection((host, port), timeout=1):
                print(f"  -> server on port {port} is live.")
                return True
        except OSError:
            time.sleep(poll_s)
            waited += poll_s
    print(f"  -> WARNING: nothing responded on port {port} within {timeout_s}s. Continuing anyway.")
    return False


def port_in_use(port, host="127.0.0.1"):
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def explain_port_busy(port):
    print("\n" + "!" * 64)
    print(f"Port {port} is already in use, so the VegaNodi server cannot start.")
    print("An older server (an earlier run, or the old project) is still running.")
    if IS_WINDOWS:
        print("Fix (PowerShell):")
        print(f"   netstat -ano | findstr :{port}")
        print("   taskkill /PID <number-in-last-column> /F")
        print(f"   or in one line:  Stop-Process -Id (Get-NetTCPConnection -LocalPort {port}).OwningProcess -Force")
    else:
        print(f"Fix:  kill $(lsof -t -i:{port})")
    print(f"Or use another port:  python start_all.py --server-port 8001  (then also change the port in frontend/vite.config.js)")
    print("!" * 64 + "\n")


def check_node(npm_cmd):
    """Vite 8 needs Node 20.19+ (or 22.12+). Warn early instead of a silent crash."""
    try:
        out = subprocess.run("node -v", shell=True, capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:
        out = ""
    if not out:
        print("WARNING: Node.js not found. Install Node 22 LTS from https://nodejs.org to run the website.")
        return False
    try:
        major, minor = (int(x) for x in out.lstrip("v").split(".")[:2])
    except ValueError:
        return True
    if major < 20 or (major == 20 and minor < 19) or (major == 22 and minor < 12):
        print(f"WARNING: Node {out} is too old for the website (needs 20.19+ or 22.12+).")
        print("         Install Node 22 LTS from https://nodejs.org, reopen PowerShell, and run again.")
        return False
    print(f"Node {out} OK.")
    return True


def main():
    parser = argparse.ArgumentParser(description="Veganodi one-command full-stack launcher")
    parser.add_argument("--mode", choices=["demo", "live", "replay"], default="demo",
                         help="demo = synthetic data, no camera; live = real camera via perception.py; "
                              "replay = run the full camera pipeline on a video file (--source clip.mp4)")
    parser.add_argument("--source", default="0", help="camera index (--mode live) or video file (--mode live/replay)")
    parser.add_argument("--no-show", action="store_true", help="perception.py without the live preview window (--mode live only)")
    parser.add_argument("--detections-file", default="detections.jsonl")
    parser.add_argument("--server-port", default="8000")
    parser.add_argument("--frontend-dir", default="frontend")
    parser.add_argument("--npm-cmd", default="npm", help="override if npm isn't on PATH — e.g. full path to npm.cmd")
    parser.add_argument("--control-port", default="8100", help="port for the Control Station operator desk")
    parser.add_argument("--control-dir", default="control_station")
    parser.add_argument("--no-control-station", action="store_true", help="don't start the Control Station desk")
    parser.add_argument("--with-poles", action="store_true",
                         help="also start a local MQTT broker (amqtt) + simulated roadside poles (demo scenario)")
    parser.add_argument("--no-dashboard", action="store_true",
                         help="also skip the Streamlit dashboard (off by default since the website replaces it)")
    parser.add_argument("--with-streamlit-dashboard", action="store_true",
                         help="also launch the older Streamlit dashboard alongside the website")
    args = parser.parse_args()
    os.environ["VEGANODI_RUN_MODE"] = args.mode   # recorded with each camera incident

    processes = []

    def start(name, cmd, cwd=None, shell=False):
        print(f"Starting {name}: {' '.join(cmd) if isinstance(cmd, list) else cmd}")
        proc = subprocess.Popen(cmd, cwd=cwd, shell=shell)
        processes.append((name, proc))
        return proc

    def stop_all():
        print("\nShutting down all Veganodi processes...")
        for name, proc in processes:
            if proc.poll() is None:
                print(f"  Stopping {name}...")
                proc.terminate()
        time.sleep(2)
        for name, proc in processes:
            if proc.poll() is None:
                print(f"  Force-killing {name}...")
                proc.kill()
        print("All processes stopped.")

    try:
      
        if args.mode == "replay" and not os.path.isfile(args.source):
            print(f"--mode replay needs a video file: --source path\\to\\clip.mp4 (got '{args.source}')")
            return
        if args.mode in ("live", "replay"):
            perception_cmd = [PYTHON, "perception.py", "--source", args.source,
                               "--out", args.detections_file]
            # use a local YOLOv8n copy if there is one (avoids a download on first run)
            for weights in ("yolov8n.pt", os.path.join(args.control_dir, "yolov8n.pt")):
                if os.path.isfile(weights):
                    perception_cmd += ["--model", weights]
                    break
            if not args.no_show:
                perception_cmd.append("--show")
            start("perception.py", perception_cmd)
            wait_for_file(args.detections_file)

       
        for port in [args.server_port] + ([] if args.no_control_station else [args.control_port]):
            if port_in_use(int(port)):
                explain_port_busy(int(port))
                return

        server_cmd = [PYTHON, "-m", "uvicorn", "server:app",
                       "--host", "0.0.0.0", "--port", args.server_port]
        start("server (uvicorn)", server_cmd)
        wait_for_port("localhost", int(args.server_port))

        if not args.no_control_station:
            if os.path.isdir(args.control_dir):
                start("control station desk", [PYTHON, "-m", "uvicorn", "app:app",
                       "--host", "0.0.0.0", "--port", args.control_port], cwd=args.control_dir)
                wait_for_port("localhost", int(args.control_port))
            else:
                print(f"WARNING: '{args.control_dir}' folder not found — Control Station desk not started.")

        if args.with_poles and os.path.isdir(args.control_dir):
            start("MQTT broker (amqtt)", [PYTHON, "-m", "amqtt.scripts.broker_script", "-c", "broker.yaml"],
                  cwd=args.control_dir)
            if wait_for_port("localhost", 1883, timeout_s=15):
                time.sleep(2)  # let the desk's MQTT client reconnect first
                start("pole simulator", [PYTHON, "simulator.py", "--scenario", "demo"], cwd=args.control_dir)
            else:
                print("WARNING: MQTT broker did not start (pip install amqtt). Poles not simulated.")

       
        # Quote npm only when its path has spaces: a quoted bare "npm" makes Windows cmd
        # resolve npm.cmd relative to the current folder (MODULE_NOT_FOUND npm-prefix.js).
        npm = f'"{args.npm_cmd}"' if " " in args.npm_cmd else args.npm_cmd
        frontend_cmd = f"{npm} run dev -- --host"
        if not os.path.isdir(args.frontend_dir):
            print(f"WARNING: frontend directory '{args.frontend_dir}' not found — "
                  f"skipping the website. Pass --frontend-dir if it's named differently.")
        else:
            check_node(args.npm_cmd)
            if not os.path.isdir(os.path.join(args.frontend_dir, "node_modules")):
                print("First run: installing website packages (npm install)...")
                subprocess.run(f"{npm} install", cwd=args.frontend_dir, shell=True, check=False)
            start("frontend (vite)", frontend_cmd, cwd=args.frontend_dir, shell=True)

        
        if args.mode == "demo":
            ci_cmd = [PYTHON, "core_intelligence.py", "--demo"]
        else:
            ci_cmd = [PYTHON, "core_intelligence.py", "--jsonl", args.detections_file]
        start("core_intelligence.py", ci_cmd)

       
        if args.with_streamlit_dashboard and not args.no_dashboard:
            start("dashboard.py (Streamlit)", [PYTHON, "-m", "streamlit", "run", "dashboard.py"])

        print("\n" + "=" * 60)
        print(f"Veganodi is running in --mode {args.mode}.")
        print(f"  Website:  http://localhost:5173  (check frontend output above for the exact URL)")
        if not args.no_control_station:
            print(f"  CONTROL STATION DESK: http://localhost:{args.control_port}/operator   (key: circuit-solvers)")
            print(f"  Public map:           http://localhost:{args.control_port}/map")
        print(f"  Portals:  http://localhost:5173/#/police  #/ambulance  #/hospital  #/citizen")
        print(f"  API:      http://localhost:{args.server_port}")
        print("Press Ctrl+C to stop everything.")
        print("=" * 60 + "\n")

        while True:
            time.sleep(1)
            for name, proc in list(processes):
                if proc.poll() is not None:
                    if name == "pole simulator" and proc.returncode == 0:
                        processes.remove((name, proc))
                        continue
                    if name == "core_intelligence.py" and args.mode == "demo" and proc.returncode == 0:
                        print("\nDemo scenario finished (its crash was confirmed by the consensus gate and is in the "
                              "Control Station queue). The server and website keep running; Force collision on the "
                              "Command Center is optional, for extra incidents.")
                        processes.remove((name, proc))
                        continue
                    if name == "perception.py" and args.mode == "replay" and proc.returncode == 0:
                        print("\nReplay video finished. Any confirmed crash is in the Control Station queue.")
                        processes.remove((name, proc))
                        continue
                    if name == "frontend (vite)":
                        print("\nWARNING: the website (vite) stopped. Scroll up for its error, or run:"
                              f"\n   cd {args.frontend_dir}; npm install; npm run dev"
                              "\n   (the API at http://localhost:%s keeps running)" % args.server_port)
                        processes.remove((name, proc))
                        continue
                    print(f"\nWARNING: {name} exited unexpectedly "
                          f"(code {proc.returncode}). Check its output above.")
                    processes.remove((name, proc))
            if not processes:
                print("All processes have exited. Shutting down launcher.")
                break

    except KeyboardInterrupt:
        pass
    finally:
        stop_all()


if __name__ == "__main__":
    main()

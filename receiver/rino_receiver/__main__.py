"""rino-receiver: see --help."""

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time

import requests

from . import __version__, conffile, gps, rescue, status
from .analysis import Analyst
from .config import ConfigError
from .monitor import SdrWorker, recover
from .remote import Remote, Runner, website_path
from .tools import benchmark, calibrate, clock_report, position, support_bundle, test_radio
from .uplink import Uplink, explain
from .wizard import Stop, describe, detect, join


class JsonLines(logging.Formatter):
    """One JSON object per line, for log collectors ([recording] log_format = json)."""

    def format(self, record):
        """Formats one message as JSON.

        Args:
            record: The message, from Python's logging.

        Returns:
            One line.
        """
        out = {
            "time": round(record.created, 3),
            "level": record.levelname,
            "part": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            out["error"] = self.formatException(record.exc_info)
        return json.dumps(out)


def list_sdrs(path):
    """Shows the SDRs that are connected, and compares them with the settings.

    Args:
        path: Path of receiver.conf.
    """
    found = detect()
    for s in found:
        print(describe(s))
        if s["driver"] == "rtlsdr":
            print(f"    Room for a serial number of up to {s['room']} characters")
    if not found:
        print("No SDR is connected.")
    try:
        wanted = Remote(path).cfg.sdrs
    except (ConfigError, OSError):
        return
    print(f"\nIn {path}:")
    here = {(s["driver"], s["serial"]) for s in found}
    single = sum(s["driver"] == "rtlsdr" for s in found) == 1
    for s in wanted:
        if s.driver not in ("rtlsdr", "hackrf") or not s.device or (s.driver, s.device) in here:
            state = "OK"
        elif s.alone and single:
            state = "not connected under this number. The only RTL-SDR here is used instead"
        else:
            state = "NOT CONNECTED. To choose again: sudo rino-update client --setup"
        print(f"  {s.name}: {s.driver}, device = {s.device or '(empty)'}: {state}")


def main():
    """Runs the command line: the service itself, or one of its tools."""
    ap = argparse.ArgumentParser(prog="rino-receiver", description="Remote SDR receiver")
    ap.add_argument("-c", "--config", default="/etc/rino/receiver.conf")
    ap.add_argument(
        "--check",
        action="store_true",
        help="check the settings, the radios and the server connection, then exit",
    )
    ap.add_argument(
        "--check-config", action="store_true", help="check only the settings, then exit"
    )
    ap.add_argument(
        "--requeue",
        action="store_true",
        help="send reports again that the server rejected, for example after correcting it",
    )
    ap.add_argument(
        "--support-bundle",
        action="store_true",
        help="write a file without secrets, for asking for help, to standard output",
    )
    ap.add_argument(
        "--show-config",
        action="store_true",
        help="show the radio settings in use, and whether they come from receiver.conf or the dashboard",
    )
    ap.add_argument(
        "--options",
        action="store_true",
        help="show every option, its value, and where the value comes from",
    )
    ap.add_argument(
        "--remote-log",
        action="store_true",
        help="show which settings came from the dashboard, from whom, and check that log",
    )
    ap.add_argument(
        "--remote-reset",
        action="store_true",
        help="use the settings of receiver.conf again instead of those from the dashboard",
    )
    ap.add_argument(
        "--join", action="store_true", help="ask the server to accept this client, and wait for it"
    )
    ap.add_argument(
        "--invite",
        metavar="CODE",
        default="",
        help="with --join: the invitation from a Super Admin",
    )
    ap.add_argument(
        "--list-sdrs",
        action="store_true",
        help="show the SDRs that are connected, and their serial numbers",
    )
    ap.add_argument(
        "--calibrate",
        metavar="SDR",
        help="measure the ppm setting of one SDR, for example: --calibrate sdr1",
    )
    ap.add_argument(
        "--benchmark",
        action="store_true",
        help="show how many SDRs this computer can handle; needs no SDR or settings",
    )
    ap.add_argument("--version", action="version", version=__version__)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # Tools that need no settings.
    if args.benchmark:
        return benchmark()
    if args.list_sdrs:
        return list_sdrs(args.config)
    try:
        # 2.0: receiver.conf, with the settings from the dashboard over it
        # Everything else needs them.
        remote = Remote(args.config)
        cfg = remote.cfg
    except ConfigError as e:
        sys.exit(f"Problem in {args.config}: {e}")

    conffile.use("rino_receiver", cfg.tuned)  # 2.7: options that replace fixed values
    if args.options:
        found = conffile.from_website(website_path(cfg))
        return print("\n".join(conffile.listing(conffile.read(args.config), found)))
    for w in cfg.warnings:
        logging.warning("%s: %s", os.path.basename(args.config), w)
    if args.check_config:
        print("The settings are OK.")
        return
    # Tools that use the settings, but not the server.
    if args.calibrate:
        return calibrate(cfg, args.calibrate)

    if args.join:
        try:
            sys.exit(join(args.config, 900, args.invite))
        except Stop as e:
            sys.exit(f"STOPPED: {e}.")
    if args.show_config or args.remote_log or args.remote_reset:
        return remote_command(args, remote)

    # The parts of the service. Tools below use them without starting threads.
    runner = Runner(lambda c, s: SdrWorker(c, s, uplink.send, ended))
    uplink = Uplink(cfg, runner.status, remote)
    analyst = Analyst(
        uplink.dir,
        lambda: any(getattr(w, "on_air", False) for w in runner.workers),
        uplink.finished,
    )

    def ended():
        """A recording is finished: it can be uploaded and analyzed."""
        uplink.finished()
        analyst.wake.set()

    if cfg.log_format == "json":
        logging.getLogger().handlers[0].setFormatter(JsonLines())
    if args.requeue:
        print(f"{uplink.requeue()} reports will be sent again.")
        return
    if args.support_bundle:
        if sys.stdout.isatty():
            sys.exit(
                "Send it to a file:  sudo rino-receiver --support-bundle > "
                + support_bundle(cfg, uplink.health())[0]
            )
        sys.stdout.buffer.write(support_bundle(cfg, uplink.health())[1])
        return
    # --check: settings, radios, clock and server, one after the other.
    if args.check:
        print(f"Settings OK. Site {cfg.site_id} ({cfg.site_name})")
        print(position(cfg))
        failed = False
        for s in cfg.sdrs:
            for f, t in s.channels:
                print(
                    f"  {s.name}: {f / 1e6:.4f} MHz, CTCSS {t} Hz, driver {s.driver}, "
                    f"device '{s.device or 'first found'}'"
                )
            ok, text = test_radio(s)
            failed |= not ok
            print(f"  {s.name}: radio {'OK' if ok else 'FAILED'}: {text}")
        if cfg.mobile:  # 3.2
            here = gps.Gps(cfg)
            here.start()
            for _ in range(20):
                if here.last:
                    break
                time.sleep(0.5)
            failed |= not here.last
            print(
                f"  GPS {'OK' if here.last else 'FAILED'}: "
                + (here.problem or f"{here.satellites or 'some'} satellites")
            )
        ok, text = clock_report()
        failed |= not ok
        print(f"  Clock {'OK' if ok else 'FAILED'}: {text}")
        wanted, max_s = uplink.longest_mb(), cfg.max_s
        try:
            answer = uplink.heartbeat(uplink.session())
        except (requests.RequestException, OSError) as e:
            sys.exit(f"Server FAILED: {explain(e)}")
        print(f"Server OK: {cfg.url}")
        if cfg.max_s != max_s:
            failed = True
            print(
                f"  Recording FAILED: max_seconds = {max_s:g} makes files of {wanted:.0f} MB, and the server "
                f"accepts {answer['max_upload_mb']:g} MB. Use at most {cfg.max_s:g}, or raise max_upload_mb there"
            )
        sys.exit(1 if failed else 0)

    try:
        # The service. First what an earlier run left behind.
        os.makedirs(uplink.dir, exist_ok=True)
        recover(cfg)
        gps.start(cfg)  # 3.2: only in a mobile client
        remote.begin(runner)
    except OSError as e:
        sys.exit(f"Cannot create the recordings folder: {e}")
    # Then run until systemd asks to stop, and end in the right order.
    done, code = threading.Event(), []

    def again():
        """3.4: ends the service, so that systemd starts it again. A hung SDR must not prevent that."""
        code.append(rescue.RESTART)
        last = threading.Timer(60, os._exit, (rescue.RESTART,))
        last.daemon = True
        last.start()
        done.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: done.set())
    uplink.start()
    analyst.start()
    runner.start(cfg)
    # systemd sets INVOCATION_ID. Without systemd nobody would start this program again.
    cfg.recover = cfg.recover and "INVOCATION_ID" in os.environ
    helper = uplink.rescue = rescue.Rescue(cfg, runner, again)
    helper.start()
    web = status.start(cfg, runner, uplink, remote)  # 2.0.2: the status page for the local network
    done.wait()
    helper.stopping.set()
    if web:
        web.shutdown()
    runner.stop()
    analyst.stop()
    uplink.stop()
    gps.stop()
    if code:
        logging.shutdown()
        os._exit(code[0])  # not waiting for threads that hang


def remote_command(args, remote):
    """2.0: what whoever is at the site can see and do about settings from the dashboard."""
    if args.remote_reset:
        print(
            "receiver.conf counts again. Now run: sudo systemctl restart rino-receiver"
            if remote.reset()
            else "Nothing to do: receiver.conf is in use."
        )
        return
    if args.remote_log:
        try:
            with open(remote.history.path) as fh:
                print(fh.read(), end="")
        except OSError:
            print("Nothing has come from the dashboard yet.")
        n, problem = remote.history.verify()
        print(
            f"{n} lines, "
            + (f"DAMAGED: {problem}" if problem else "none altered or missing in between")
        )
        sys.exit(1 if problem else 0)
    r = remote.report()
    print(
        f"Source: {r['source']}"
        + (
            f", revision {r['revision']}, SHA-256 {r['sha256']}"
            if r["source"] == "dashboard"
            else ""
        )
    )
    print(
        f"Changes from the dashboard: {'allowed' if r['allow'] else 'refused by [remote] allow = no'}"
    )
    print(json.dumps(r["settings"], indent=1))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""A pretend gpsd for the demo and the tests: a car that drives in circles, on the port that is given."""

import json
import math
import socketserver
import sys
import time

MIDDLE = 40.866, -73.040  # Suffolk County, New York
ROUND_S = 240  # seconds for one round
RADIUS = 0.035  # degrees


class Car(socketserver.StreamRequestHandler):
    """Answers one program, once a second, as gpsd does."""

    def handle(self):
        """Sends positions until the program goes away."""

        def say(**m):
            """Sends one message.

            Args:
                m: Its content.
            """
            self.wfile.write((json.dumps(m) + "\r\n").encode())

        say(**{"class": "VERSION", "release": "pretend", "proto_major": 3, "proto_minor": 14})
        try:
            self.rfile.readline()
            say(**{"class": "DEVICES", "devices": [{"class": "DEVICE", "path": "/dev/ttyACM0"}]})
            while True:
                turn = time.time() / ROUND_S * 2 * math.pi
                lat = MIDDLE[0] + RADIUS * math.sin(turn)
                lon = MIDDLE[1] + 1.3 * RADIUS * math.sin(2 * turn)
                say(**{"class": "TPV", "mode": 3, "lat": lat, "lon": lon, "speed": 22.4})
                say(
                    **{
                        "class": "SKY",
                        "satellites": [{"PRN": n, "used": n < 9} for n in range(12)],
                    }
                )
                time.sleep(1)
        except OSError:
            pass


class Server(socketserver.ThreadingTCPServer):
    """Listens on this computer only."""

    allow_reuse_address = daemon_threads = True


if __name__ == "__main__":
    Server(("127.0.0.1", int(sys.argv[1])), Car).serve_forever()

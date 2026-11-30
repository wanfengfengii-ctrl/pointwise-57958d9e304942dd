import argparse
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Event

from demo import cluster, initialize
from rounds.http import PeerUnavailable, make_server, post_json, running
from rounds.storage import ApiError


class PublicRoutes:
    def __init__(self, endpoints):
        self.endpoints = endpoints

    def dispatch(self, route, body):
        endpoint = self.endpoints["duty"]
        if route.startswith("/stations/"):
            station, separator, suffix = route[len("/stations/"):].partition("/")
            if station not in ("A", "B") or not separator or not suffix or suffix.startswith("_/"):
                raise ApiError(404, "route_not_found")
            endpoint = self.endpoints[station]
            route = "/" + suffix
        try:
            return post_json(endpoint, route, body)
        except PeerUnavailable as error:
            raise ApiError(503, "upstream_unavailable") from error


@contextmanager
def serving(directory, port):
    with cluster(directory) as endpoints:
        initialize(endpoints["duty"])
        server = make_server(PublicRoutes(endpoints), port)

        class Handler(server.RequestHandlerClass):
            def do_GET(self):
                if self.path == "/healthz":
                    self.send_json(200, {"status": "ready"})
                else:
                    self.send_json(404, {"error": "route_not_found"})

        server.RequestHandlerClass = Handler
        with running(server) as address:
            yield address


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", choices=("127.0.0.1",), default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--directory", type=Path)
    args = parser.parse_args()
    with ExitStack() as stack:
        directory = args.directory
        if directory is None:
            directory = stack.enter_context(tempfile.TemporaryDirectory(prefix="greenhouse-api-"))
        with serving(directory, args.port) as address:
            print(address, flush=True)
            try:
                Event().wait()
            except KeyboardInterrupt:
                return


if __name__ == "__main__":
    main()

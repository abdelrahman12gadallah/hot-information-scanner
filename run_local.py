import errno
import logging
import webbrowser
from threading import Thread

from waitress import create_server

from app import app


def main():
    logging.basicConfig(level=logging.INFO)
    try:
        server = create_server(app, host="127.0.0.1", port=3000, threads=6)
    except OSError as error:
        if error.errno != errno.EADDRINUSE and getattr(error, "winerror", None) != 10048:
            raise
        server = create_server(app, host="127.0.0.1", port=0, threads=6)

    url = f"http://127.0.0.1:{server.effective_port}/"
    print(f"Hot Information Scanner: {url}", flush=True)
    Thread(target=webbrowser.open, args=(url,), daemon=True).start()
    server.run()


if __name__ == "__main__":
    main()

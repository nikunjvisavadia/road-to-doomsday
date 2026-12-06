"""Tiny static file server with Range support (Instagram's downloader asks for byte ranges).
Usage: python -m pipeline.fileserver <port> <directory>. Serves files only - no listings."""
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    root = '.'

    def do_HEAD(self):
        self.respond(False)

    def do_GET(self):
        self.respond(True)

    def respond(self, body):
        rel = os.path.normpath(self.path.split('?', 1)[0].lstrip('/'))
        path = os.path.join(self.root, rel)
        if rel.startswith('..') or os.path.isabs(rel) or not os.path.isfile(path) or not path.endswith('.mp4'):
            self.send_error(404)
            return
        size = os.path.getsize(path)
        start, end = 0, size - 1
        m = re.match(r'bytes=(\d*)-(\d*)$', self.headers.get('Range', '').strip())
        partial = False
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            if start > end or start >= size:
                self.send_response(416)
                self.send_header('Content-Range', f'bytes */{size}')
                self.end_headers()
                return
            partial = True
        self.send_response(206 if partial else 200)
        self.send_header('Content-Type', 'video/mp4')
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Content-Length', str(end - start + 1))
        if partial:
            self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        self.end_headers()
        if body:
            with open(path, 'rb') as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(1 << 16, left))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    left -= len(chunk)

    def log_message(self, fmt, *args):
        sys.stdout.write('%s %s %s\n' % (self.log_date_time_string(), self.headers.get('User-Agent', '-')[:60], fmt % args))
        sys.stdout.flush()


if __name__ == '__main__':
    Handler.root = os.path.abspath(sys.argv[2])
    ThreadingHTTPServer(('127.0.0.1', int(sys.argv[1])), Handler).serve_forever()

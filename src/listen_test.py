#!/usr/bin/env python3
"""Test of rt_live.listen(): a request sent while no process is serving must be answered by the process that starts next, when the
listening socket is handed over as systemd does (deploy/stela-gtfs-rt.socket). Usage: STELA_HOME=home listen_test.py (needs out/gtfs.zip)"""
import os, socket, subprocess, sys
SRC = os.path.dirname(os.path.abspath(__file__))
if len(sys.argv) > 1 and sys.argv[1] == 'serve':       # the new process: takes the socket as fd 3 and answers one request
    sys.path.insert(0, SRC)
    import rt_live as L
    server = L.ThreadingHTTPServer(('127.0.0.1', 0), L.H, bind_and_activate=False); L.listen(server)
    server.daemon_threads = False          # so that server_close() waits for the answer
    server.handle_request(); server.server_close(); sys.exit(0)
if len(sys.argv) > 1 and sys.argv[1] == 'launch':      # what systemd does: the socket as fd 3, LISTEN_PID and LISTEN_FDS, then exec
    os.dup2(int(sys.argv[2]), 3); os.set_inheritable(3, True)
    os.environ.update(LISTEN_PID=str(os.getpid()), LISTEN_FDS='1')
    os.execv(sys.executable, [sys.executable, __file__, 'serve'])
held = socket.socket(); held.bind(('127.0.0.1', 0)); held.listen(16); held.set_inheritable(True)
c = socket.create_connection(held.getsockname()); c.sendall(b'GET /health HTTP/1.0\r\n\r\n')      # nobody is serving yet: it waits
p = subprocess.Popen([sys.executable, __file__, 'launch', str(held.fileno())], pass_fds=(held.fileno(),))
c.settimeout(60); body = b''
while chunk := c.recv(65536): body += chunk
p.wait()
ok = body.startswith(b'HTTP/1.0 200') and b'"polls"' in body
print('the request sent before the server started was answered' if ok else f'FAILED: {body[:200]!r}')
sys.exit(0 if ok else 1)

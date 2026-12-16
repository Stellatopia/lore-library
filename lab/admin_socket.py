"""Forward a private local test socket to a disposable Docker PostgreSQL Unix socket."""

import socket
import subprocess
import sys
import threading

perl = r"""
use IO::Socket::UNIX;
my $s = IO::Socket::UNIX->new(Peer=>"/var/run/postgresql/.s.PGSQL.5432") or die;
if (fork()==0) {while(sysread(STDIN,$b,65536)){print $s $b;} shutdown($s,1);exit}
$|=1;while(sysread($s,$b,65536)){print STDOUT $b;}
"""


def bridge(conn):
    with conn:
        subprocess.run(
            ["docker", "exec", "-i", sys.argv[1], "perl", "-e", perl], stdin=conn, stdout=conn, check=True
        )


with socket.socket(socket.AF_UNIX) as sock:
    sock.bind(sys.argv[2])
    sock.listen()
    while True:
        threading.Thread(target=bridge, args=(sock.accept()[0],), daemon=True).start()

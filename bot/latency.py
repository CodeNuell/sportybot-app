"""Where do the ~1.5 seconds per poll go? Times DNS, connect, and repeated requests on one kept-alive connection."""
import http.client, socket, time
from urllib.parse import urlsplit
import scanner

u = urlsplit(scanner.FAST_URL.format(0))
t = time.time()
ip = socket.getaddrinfo(u.hostname, 443 if u.scheme == "https" else 80)[0][4][0]
print(f"DNS lookup: {1000 * (time.time() - t):.0f} ms -> {ip}")
cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
c = cls(u.netloc, timeout=10)
t = time.time()
c.connect()
print(f"TCP + TLS connect: {1000 * (time.time() - t):.0f} ms")
for i in range(1, 7):
    path = urlsplit(scanner.FAST_URL.format(int(time.time() * 1000)))
    t0 = time.time()
    c.request("GET", path.path + "?" + path.query, headers={**scanner.HEADERS, "accept-encoding": "gzip"})
    r = c.getresponse()
    t1 = time.time()
    body = r.read()
    t2 = time.time()
    print(f"request {i}: first byte {1000 * (t1 - t0):.0f} ms | download {1000 * (t2 - t1):.0f} ms | {len(body) / 1024:.0f} KB"
          f" | edge={r.getheader('x-amz-cf-pop')} cache={r.getheader('x-cache')}")
    time.sleep(1)

"""A seekable HTTP reader for opening a remote ZIP without downloading it all."""

import io
import http.client
import re
import time
import urllib.error
import urllib.request


class HTTPRangeFile(io.RawIOBase):
    def __init__(self, url, block_bytes=8 * 1024**2):
        super().__init__()
        self.url, self.block_bytes = url, block_bytes
        self.position = self.bytes_received = 0
        self.cache_start, self.cache = 0, b""
        self.size = None
        self.validator = None
        self.modified = None
        self._fetch(0, 0)  # Learn the size from a one-byte response.

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=io.SEEK_SET):
        bases = {io.SEEK_SET: 0, io.SEEK_CUR: self.position, io.SEEK_END: self.size}
        if whence not in bases or bases[whence] + offset < 0:
            raise ValueError("Invalid seek")
        self.position = bases[whence] + offset
        return self.position

    def _fetch(self, start, end):
        # Retry a complete byte range, so interrupted transfers cannot duplicate rows.
        headers = {"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"}
        if self.validator:
            headers["If-Range"] = self.validator
        for attempt in range(3):
            try:
                request = urllib.request.Request(self.url, headers=headers)
                with urllib.request.urlopen(request, timeout=60) as response:
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)",
                                         response.headers.get("Content-Range", ""))
                    if response.status != 206 or not match:
                        raise ValueError("Source must support HTTP Range; received a non-range response")
                    first, last, size = map(int, match.groups())
                    if (first, last) != (start, end) or self.size not in (None, size):
                        raise ValueError("Source size or requested byte range changed")
                    validator = response.headers.get("ETag") or response.headers.get("Last-Modified")
                    if self.validator and validator != self.validator:
                        raise ValueError("Source revision changed during the scan")
                    self.size, self.validator = size, validator
                    self.modified = response.headers.get("Last-Modified")
                    data = response.read(end - start + 1)
                    self.bytes_received += len(data)
                    if len(data) != end - start + 1:
                        raise OSError("Incomplete HTTP range")
                    return data
            except (OSError, TimeoutError, http.client.IncompleteRead) as error:
                if isinstance(error, urllib.error.HTTPError) and error.code not in (429, 500, 502, 503, 504):
                    raise
                if attempt == 2:
                    raise
                time.sleep(2**attempt)

    def read(self, size=-1):
        # Cache a small compressed block instead of making one HTTP call per ZIP read.
        remaining = max(0, self.size - self.position)
        size = remaining if size < 0 else min(size, remaining)
        chunks = []
        while size:
            offset = self.position - self.cache_start
            if not 0 <= offset < len(self.cache):
                self.cache_start = self.position
                end = min(self.size, self.position + self.block_bytes) - 1
                self.cache = self._fetch(self.position, end)
                offset = 0
            chunk = self.cache[offset:offset + size]
            chunks.append(chunk)
            self.position += len(chunk)
            size -= len(chunk)
        return b"".join(chunks)

"""Print chrome impersonate tokens supported by installed curl_cffi."""
import curl_cffi
from curl_cffi.requests import BrowserType

print("curl_cffi", curl_cffi.__version__)
tokens = sorted(
    (b.value for b in BrowserType if b.value.startswith("chrome")),
    key=lambda s: (len(s), s),
)
print(tokens)

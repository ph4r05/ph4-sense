# haaska: origin and local changes

Upstream: https://github.com/mike-grant/haaska, `master` at `9c2110c` (2022-10-23). Last release: 1.1.0 (2019).

Local changes in `haaska/haaska.py`:

- `_normalize_cert`, `_normalize_verify`: accept the usual spellings of `ssl_client` and `ssl_verify`, for example an empty list.
- `get_url`: removes a trailing `/api` only as a suffix.
- Formatting (black, isort).

Not from upstream: `build.sh`, `template.yml`, pinned `requirements.txt`, Python 3.14 runtime.

To see the changes, or to move them to a newer upstream version:

```bash
git clone https://github.com/mike-grant/haaska /tmp/haaska-upstream
git -C /tmp/haaska-upstream checkout 9c2110c
diff -u /tmp/haaska-upstream/haaska.py haaska/haaska/haaska.py
```

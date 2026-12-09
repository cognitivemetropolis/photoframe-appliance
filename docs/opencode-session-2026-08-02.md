# Deploying pillow-heic to Trixie on Raspberry Pi

**Session ID:** ses_03bcbbd73ffe242Wu7ZfamuUFv
**Created:** 8/2/2026, 2:39:47 PM
**Updated:** 8/2/2026, 2:57:33 PM

---

## User

take a peek in the folder and get up to speed. I am having trouble deploying. I'm deploying to trixie on a raspberry pi 3A+. I'm getting an error pillow-heic module is not installed but I can verify its installing version 15.

---

## Assistant

_Thinking:_

**Clarifying pillow-heif versus pillow-heic**

**Tool: task**

**Input:**
```json
{
  "command": "take a peek in the folder and get up to speed. I am having trouble deploying. I'm deploying to trixie on a raspberry pi 3A+. I'm getting an error pillow-heic module is not installed but I can verify its installing version 15.",
  "description": "Inspect deployment and HEIC",
  "prompt": "Explore this repository thoroughly enough to understand the app and Raspberry Pi deployment. Focus on dependency declarations, install/deploy scripts, Docker/systemd/config, image handling, and every Pillow/HEIC import or error message. Diagnose why deployment on Debian Trixie Raspberry Pi 3A+ reports pillow-heic not installed despite apparent version 15 installation. Do not edit files. Return concise findings with exact file paths and line numbers, likely root cause, and suggested verification/fix commands. Also distinguish pillow-heic, pillow-heif, pyheif, and Pillow versions if relevant.",
  "subagent_type": "explore",
  "task_id": ""
}
```

**Output:**
```
<task id="ses_03bcb9100ffej13mSWoOvatjwf" state="completed">
<task_result>
## Findings

### App and image-handling flow

- `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/app.py:10` imports `pillow_heif`.
- `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/app.py:14` imports Pillow as `from PIL import Image`.
- `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/app.py:16` calls `pillow_heif.register_heif_opener()`, registering HEIC/HEIF support with Pillow at application import time.
- `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/app.py:32` recognizes `.heic` and `.heif` suffixes.
- `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/app.py:152-163`:
  - Opens HEIC/HEIF through `PIL.Image.open`.
  - Converts RGBA/P/LA to RGB.
  - Saves converted output as JPEG.
  - Returns the only HEIC-specific application error: `Failed to convert {orig_name}: {e}`.
- Non-HEIC files are copied verbatim at `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/app.py:164-167`; there is no general image validation.
- Tests explicitly exercise HEIC generation and conversion:
  - `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/tests/test_app.py:7-8`
  - `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/tests/test_app.py:34-39`
  - `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/tests/test_app.py:75-94`
  - `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/tests/test_app.py:96-111`

### Dependencies

`/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/requirements.txt` declares:

- `fastapi>=0.110`
- `uvicorn[standard]>=0.27`
- `python-multipart>=0.0.9`
- `pillow>=10.0` — Pillow, imported as `PIL`
- `pillow-heif>=0.16` — the HEIF/HEIC-to-Pillow bridge, imported as `pillow_heif`
- `pytest` and `httpx` for tests

There is no declaration for `pillow-heic` or `pyheif`.

The checked-in local virtual environment contains:

- Pillow `12.3.0`:  
  `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/.venv/lib/python3.13/site-packages/pillow-12.3.0.dist-info/METADATA:1-3`
- `pillow_heif` `1.5.0`:  
  `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/.venv/lib/python3.13/site-packages/pillow_heif-1.5.0.dist-info/METADATA:1-4`
- `pillow_heif` requires `pillow>=11.1.0`:  
  `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/.venv/lib/python3.13/site-packages/pillow_heif-1.5.0.dist-info/METADATA:35`
- Native HEIF extension exists at:  
  `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/.venv/lib/python3.13/site-packages/_pillow_heif.cpython-313-aarch64-linux-gnu.so`

The local environment is Python 3.13 and excludes system site packages:

- `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/.venv/pyvenv.cfg:1-5`
- `include-system-site-packages = false`

### Deployment/configuration

There are no Dockerfiles, Docker Compose files, shell install scripts, checked-in systemd unit files, nginx configs, or other deployment configuration files in the repository.

Documented installation:

- `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/README.md:21-26`
- `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/README.md:70-80`

```bash
pip install -r requirements.txt
python app.py
```

Documented systemd example:

- `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/EA-LAN-Photo-Upload-App.md:268-288`

```ini
User=timpatrick
WorkingDirectory=/home/timpatrick/photo-upload
ExecStart=/usr/bin/python3 -m uvicorn app:app --host 0.0.0.0 --port 8080
```

This is only documentation, not an installed unit. The key deployment risk is that the example systemd command uses `/usr/bin/python3`, while installation may have been performed into `.venv`.

Upload directory behavior:

- Default `/home/Pictures`: `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/app.py:20`
- CLI/env precedence: `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/app.py:40-42`
- Startup creates the directory: `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/app.py:68-74`
- README warns that `/home/Pictures` is usually not writable: `/home/timpatrick/.openclaw/workspace/experiments/Photo_Upload_Webapp/README.md:68`

## Diagnosis: why “pillow-heic not installed” can occur

The most likely cause is a package-name/import/environment mismatch.

1. **The project uses `pillow-heif`, not `pillow-heic`.**  
   The distribution name is `pillow-heif`; the Python import is `pillow_heif`. The app never imports `pillow_heic`.

2. **“Version 15” is probably Pillow, not the HEIF bridge.**  
   Pillow’s current major version may be reported as `15.x`, but that does not install the separate `pillow-heif` package. Pillow itself does not provide the `pillow_heif` module.

3. **The systemd example explicitly invokes system Python.**  
   If `pillow-heif` was installed with:

   ```bash
   .venv/bin/pip install -r requirements.txt
   ```

   but systemd runs:

   ```bash
   /usr/bin/python3 -m uvicorn ...
   ```

   then the service cannot see the virtual-environment packages. This is the strongest repository-specific explanation.

4. **The reported wording may come from an external deployment check.**  
   The repository contains no `"pillow-heic not installed"` message. The only relevant application error is the conversion failure at `app.py:163`. Therefore the exact “not installed” diagnostic is likely from a setup script, service log, health check, or operator command outside this repository.

5. **Debian Trixie/Pi architecture may add a native-wheel issue, but the local environment shows the expected solution.**  
   The repository’s local `.venv` contains an AArch64 Python 3.13 native extension and bundled libheif libraries, indicating that `pillow_heif` can work when the correct interpreter/environment is used. A Pi 3A+ may instead be running 32-bit ARM (`armv7l`/`armhf`), Python 3.13, or a different Python than the one used for installation. In that case pip may install metadata or fail to obtain a compatible wheel, while the runtime still cannot import the native module.

## Package distinction

- **Pillow**: distribution `Pillow`; import `PIL`; image library. The local environment has `12.3.0`.
- **pillow-heif**: distribution `pillow-heif`/metadata currently shown as `pillow_heif`; import `pillow_heif`; bridges libheif into Pillow. The local environment has `1.5.0`.
- **pillow-heic**: different/older package naming, not declared or imported here. Installing it does not satisfy this app’s `import pillow_heif`.
- **pyheif**: separate libheif binding; not declared or imported here. Installing it does not satisfy `import pillow_heif`.

## Suggested verification commands on the Pi

Run these as the same user that owns/runs the service:

```bash
uname -m
cat /etc/os-release
python3 --version
/usr/bin/python3 --version
which python3
which pip
python3 -m pip --version
```

Check both system Python and the project virtual environment:

```bash
/usr/bin/python3 -c "import sys; print(sys.executable); import PIL; print('Pillow', PIL.__version__); import pillow_heif; print('pillow_heif', pillow_heif.__version__)"
```

```bash
/home/timpatrick/photo-upload/.venv/bin/python -c "import sys; print(sys.executable); import PIL; print('Pillow', PIL.__version__); import pillow_heif; print('pillow_heif', pillow_heif.__version__)"
```

If the project is elsewhere, substitute its actual path.

Inspect installed distributions without relying on the `pip` executable:

```bash
python3 -m pip show Pillow pillow-heif pillow-heic pyheif
python3 -m pip list | grep -Ei 'pillow|heif|heic|pyheif'
```

Inspect the service’s actual executable and logs:

```bash
systemctl cat photo-upload.service
systemctl show photo-upload.service -p ExecStart -p User -p WorkingDirectory
journalctl -u photo-upload.service -b --no-pager
```

Confirm what Python systemd is using:

```bash
sudo -u timpatrick /usr/bin/python3 -c "import sys; print(sys.executable); print(sys.path); import pillow_heif"
```

Confirm the virtual environment’s native architecture:

```bash
/home/timpatrick/photo-upload/.venv/bin/python -c "import platform, sys; print(platform.machine()); print(sys.version); import pillow_heif; print(pillow_heif.__version__)"
```

## Likely fix

Install and run with the same interpreter, preferably the venv:

```bash
cd /home/timpatrick/photo-upload
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -c "import PIL, pillow_heif; print(PIL.__version__, pillow_heif.__version__)"
```

Then make the systemd `ExecStart` use that exact interpreter:

```ini
ExecStart=/home/timpatrick/photo-upload/.venv/bin/python -m uvicorn app:app --host 0.0.0.0 --port 8080
```

Alternatively, if deliberately using system Python, install into that interpreter and verify with that interpreter:

```bash
/usr/bin/python3 -m pip install --break-system-packages -r /home/timpatrick/photo-upload/requirements.txt
/usr/bin/python3 -c "import PIL, pillow_heif; print(PIL.__version__, pillow_heif.__version__)"
```

For a 32-bit Pi OS or unsupported Python/architecture, first verify `uname -m` and Python version. If no compatible `pillow-heif` wheel is available, use a supported 64-bit Python environment or install the required native build dependencies and build from source; do not substitute `pillow-heic` or `pyheif` unless the application code is changed accordingly.
</task_result>
</task>
```

---

## Assistant

The app requires **`pillow-heif`**, imported as `pillow_heif` (`app.py:10`), not `pillow-heic`. The likely issue is systemd using `/usr/bin/python3` while dependencies are installed in `.venv` (`EA-LAN-Photo-Upload-App.md:280`).

Verify on the Pi:
```bash
.venv/bin/python -c "import PIL, pillow_heif; print(PIL.__version__, pillow_heif.__version__)"
```
Then set systemd to `ExecStart=/path/to/photo-upload/.venv/bin/python -m uvicorn app:app --host 0.0.0.0 --port 8080`.

---

## User

what does it mean to "set systemd to"?

---

## Assistant

_Thinking:_

The user is asking what it means to "set systemd to" ExecStart. They want to understand how to change the systemd service file. I should explain briefly what systemd is and how to edit the service file. Keep it concise.

Systemd is the Linux service manager that auto-starts your app on boot. The "service file" is a small `.service` text file defining how it runs, including which `ExecStart=` command to execute.

To change it:

1. Find your service file (e.g., `/etc/systemd/system/photo-upload.service`).
2. Edit the `ExecStart=` line to point to your venv's Python.
3. Reload and restart:

```bash
sudo systemctl daemon-reload
sudo systemctl restart photo-upload.service
```

---

## User

i am not installing as a service. i'm just running the python as a test in venv.

---

## Assistant

_Thinking:_

The user is running the Python app directly in a venv for testing, not as a systemd service. So the systemd advice doesn't apply. The issue is simpler: their venv must have `pillow-heif` installed properly. The user said they're "installing version 15" - that's likely Pillow, not pillow-heif. The key diagnostic: they need to confirm `pillow-heif` is installed in the venv, not just Pillow.

Let me give a quick answer about checking the venv directly.

OK, then run from inside your venv:

```bash
cd /path/to/Photo_Upload_Webapp
source .venv/bin/activate
python -c "import PIL, pillow_heif; print(PIL.__version__, pillow_heif.__version__)"
```

If it errors, install the missing piece:

```bash
pip install pillow-heif
```

The app imports `pillow_heif` (`app.py:10`) — that's the package named `pillow-heif` on PyPI. "Version 15" is almost certainly Pillow, which is separate.

---


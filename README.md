# Cam2Nas

📸 小狗把湿鼻尖凑到镜头前，你按了一次快门，卡里多了一对 RAW 和 JPEG。回到家，把卡交给 Cam2Nas，先看看它们在 NAS 上会住进哪个文件夹，同名的 XMP 编辑记录也能一起搬家。拷完翻开批次账本，每个文件做过什么校验，都能查到。

One wet nose, one shutter click, two files to keep together. Cam2Nas brings RAWs, JPEGs and their sidecars home from your camera card to a local disk or NAS. Preview the folders in the React interface before copying. After the import, the FastAPI backend records each file’s verification result in a SQLite ledger.

## Run from source

Use Python 3.10+ and Node.js 22.12+ on Windows. From the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
.\.venv\Scripts\python backend/main.py
```

The launcher opens the local web interface, normally on port 8000. Choose the card or a test folder as the source and an existing folder as the destination. The first run starts with empty path presets. The ledger and logs live under `~/.cam2nas`; set `CAM2NAS_DATA_DIR` to choose another location.

For a native desktop window with Windows file pickers, install `pywebview` in the same environment and run `.\.venv\Scripts\python desktop_app.py` after the frontend build.

## Try an import

1. Place a few sample JPEGs in a temporary source folder. You can add a RAW image and a same-stem XMP sidecar.
2. Open the intake workspace, select an empty destination and run the scan. Review dates, file pairings and proposed archive paths.
3. Start the import. Inspect verification outcomes in the batch ledger and export a CSV if you need a record. Full-hash and sampled verification have distinct statuses. Check which one your batch used before clearing a card.

The direct-transfer workspace handles arbitrary files and folders. The duplicate workspace confirms exact duplicates and offers a recoverable quarantine. Use the app locally with your own account and storage.

## Test

```powershell
.\.venv\Scripts\python -m pip install -r requirements-test.txt
.\.venv\Scripts\python -m pytest -q
```

Tests generate temporary media and databases. Install `pillow-heif` to enable HEIF previews. The core import path accepts HEIF files without a preview. The user interface is in Chinese. MIT licensed.

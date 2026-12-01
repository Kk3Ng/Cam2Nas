# Cam2Nas

📸 小狗把湿鼻尖凑到镜头前，你按了一次快门，卡里多了一对 RAW 和 JPEG。回到家，把卡交给 Cam2Nas，先看看它们在 NAS 上会住进哪个文件夹，同名的 XMP 编辑记录也能一起搬家。拷完翻开批次账本，每个文件做过什么校验，都能查到。

One wet nose, one shutter click, two files to keep together. Cam2Nas brings RAWs, JPEGs and their sidecars home from your camera card to a local disk or NAS. Preview the folders in the React interface before copying. After the import, the FastAPI backend records each file’s verification result in a SQLite ledger.

## 清卡之前，你想知道什么？

最让人犹豫的是下一趟出门前，相机问你要不要格式化。NAS 上已经有几百个文件，可哪几张是上次就有的？那张调过颜色的照片，XMP 跟着 RAW 走了吗？两张卡上都叫 `DSC_0001.JPG` 的照片，会不会撞名？Cam2Nas 把这些问题放进同一次入库流程里。

- **复制前先核对计划。** 选卡和目标目录，预览素材的拍摄日期、文件配对和归档位置。跨好几天的旅行可以分开命名，个别文件也能改去另一个事件目录，避免复制完再对着一堆文件名猜。
- **复制后有据可查。** 按批次查看哪些文件已写入、用了完整哈希还是抽样校验、哪些还需要处理。遇到同名但内容不同的文件，程序会为目标区分命名。下次回来，还能翻 SQLite 账本或导出 CSV 核对这一批。

**Why build it?** The hard part of a card import comes a week later, when the camera asks to format the card. A folder full of thumbnails tells you very little about a missing sidecar, a name collision or an interrupted copy. Cam2Nas lets you inspect the plan while the originals are still on the card, then look up the outcome per file. Full-hash and sampled checks are distinguished in the ledger, so you can decide whether a batch has the verification you need before reusing the card.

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

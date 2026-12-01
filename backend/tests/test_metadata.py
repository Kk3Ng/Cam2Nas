import os
import tempfile
import pytest
from pathlib import Path
from datetime import datetime
from app.services.metadata_service import extract_metadata, parse_date_from_filename

def test_parse_date_from_filename():
    dt1 = parse_date_from_filename("DJI_20260815_142301_0001_D.MP4")
    assert dt1 == datetime(2026, 8, 15, 14, 23, 1)

    dt2 = parse_date_from_filename("IMG_20260910_120000.JPG")
    assert dt2 == datetime(2026, 9, 10, 12, 0, 0)

    dt3 = parse_date_from_filename("random_name_123.jpg")
    assert dt3 is None

def test_extract_metadata_fallback_mtime():
    with tempfile.TemporaryDirectory() as tmpdir:
        dummy_file = Path(tmpdir) / "sample_video.mp4"
        dummy_file.write_bytes(b"dummy video content 12345")

        meta = extract_metadata(str(dummy_file))
        assert meta["file_name"] == "sample_video.mp4"
        assert meta["file_type"] == "VIDEO"
        assert meta["file_size"] == 25
        assert isinstance(meta["shot_time"], datetime)
        assert meta["model"] is not None

def test_extract_metadata_action_camera_tag():
    with tempfile.TemporaryDirectory() as tmpdir:
        dji_file = Path(tmpdir) / "DJI_20260801_102030_0001_D.MP4"
        dji_file.write_bytes(b"dji fake binary")

        meta = extract_metadata(str(dji_file))
        assert meta["file_type"] == "VIDEO"
        assert meta["make"] == "DJI"
        assert "DJI" in meta["model"]
        assert meta["shot_time"] == datetime(2026, 8, 1, 10, 20, 30)

def test_extract_metadata_companion_sidecar(monkeypatch):
    with tempfile.TemporaryDirectory() as tmpdir:
        mov_file = Path(tmpdir) / "MVI_1234.MOV"
        thm_file = Path(tmpdir) / "MVI_1234.THM"
        mov_file.write_bytes(b"fake mov")
        thm_file.write_bytes(b"fake thm")

        expected_dt = datetime(2015, 4, 17, 20, 51, 6)
        def mock_exif(fpath):
            if fpath.endswith(".THM") or fpath.endswith(".thm"):
                return {"shot_time": expected_dt, "make": "Canon", "model": "Canon IXY DIGITAL 220 IS"}
            return {"shot_time": None, "make": None, "model": None}

        monkeypatch.setattr("app.services.metadata_service.extract_exif_data", mock_exif)

        meta = extract_metadata(str(mov_file))
        assert meta["file_type"] == "VIDEO"
        assert meta["shot_time"] == expected_dt
        assert meta["make"] == "Canon"
        assert "Canon IXY" in meta["model"]

import os
import tempfile
from pathlib import Path
from app.services.pairing_service import identify_asset_pairs

def test_raw_jpeg_pairing():
    with tempfile.TemporaryDirectory() as tmpdir:
        raw_path = Path(tmpdir) / "DSC_0100.ARW"
        jpg_path = Path(tmpdir) / "DSC_0100.JPG"
        other_path = Path(tmpdir) / "DSC_0101.JPG"

        items = [
            {"source_path": str(raw_path), "file_name": "DSC_0100.ARW"},
            {"source_path": str(jpg_path), "file_name": "DSC_0100.JPG"},
            {"source_path": str(other_path), "file_name": "DSC_0101.JPG"}
        ]

        paired = identify_asset_pairs(items)

        # 验证 DSC_0100 的两个文件拥有相同的 pair_group_id
        assert paired[0]["pair_group_id"] is not None
        assert paired[0]["pair_group_id"] == paired[1]["pair_group_id"]
        assert paired[0]["pair_role"] == "RAW_PRIMARY"
        assert paired[1]["pair_role"] == "JPEG_SECONDARY"

        # 验证独立文件
        assert paired[2]["pair_group_id"] is None
        assert paired[2]["pair_role"] == "SOLO"

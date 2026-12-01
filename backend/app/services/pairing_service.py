import re
from pathlib import Path
from typing import List, Dict, Any
from ..config import RAW_EXTENSIONS, IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, SIDECAR_EXTENSIONS, AUDIO_EXTENSIONS


def _extract_canonical_stem(filename: str) -> str:
    """
    提取用于关联伴生文件的规范化主文件名：
    兼容普通同名 (IMG_0001.CR2 + IMG_0001.XMP) 以及 Sony 视频伴生 XML (C0001.MP4 + C0001M01.XML)。
    """
    stem = Path(filename).stem.lower()
    # Sony M4ROOT 伴生元数据特征: C0001M01.XML -> c0001
    m_sony = re.match(r"^(c\d{4})m\d{2}$", stem)
    if m_sony:
        return m_sony.group(1)
    return stem


def identify_asset_pairs(file_records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    识别 RAW+JPEG 配对组及 Sidecar 伴生文件（如 .xmp, .aae, .srt, .thm, .xml, .wav）：
    1. 属于同一组的素材赋予相同的 pair_group_id。
    2. 关键改进：将组内主媒体文件（RAW > IMAGE > VIDEO）的拍摄时间、设备与所属日期同步给无 EXIF 的伴生文件，
       确保伴生文件（如日后修图生成的 .xmp）与主文件 100% 归档至同一目标目录，绝不失散分家！
    """
    groups: Dict[str, List[Dict[str, Any]]] = {}

    for item in file_records:
        if item.get("file_type") == "ERROR":
            item["pair_group_id"] = None
            item["pair_role"] = "SOLO"
            continue

        path = Path(item["source_path"])
        canonical_stem = _extract_canonical_stem(path.name)
        parent_norm = str(path.parent).lower().rstrip("\\/")
        group_key = f"{parent_norm}::{canonical_stem}"
        groups.setdefault(group_key, []).append(item)

    for key, group_items in groups.items():
        if len(group_items) > 1:
            exts = [Path(x["source_path"]).suffix.lower() for x in group_items]
            has_raw = any(e in RAW_EXTENSIONS for e in exts)
            has_img = any(e in IMAGE_EXTENSIONS for e in exts)
            has_vid = any(e in VIDEO_EXTENSIONS for e in exts)
            has_sidecar = any(e in SIDECAR_EXTENSIONS or e in AUDIO_EXTENSIONS for e in exts)

            # 挑选组内最具权威性的主媒体记录（优先级：RAW > VIDEO > IMAGE）以向伴生文件对齐拍摄时间与设备
            anchor = None
            for priority_set in (RAW_EXTENSIONS, VIDEO_EXTENSIONS, IMAGE_EXTENSIONS):
                for itm in group_items:
                    if Path(itm["source_path"]).suffix.lower() in priority_set:
                        anchor = itm
                        break
                if anchor:
                    break

            # 将伴生文件（Sidecar）的日期与机型对齐到主媒体文件，防止归档目录分裂
            if anchor and has_sidecar:
                for itm in group_items:
                    ext = Path(itm["source_path"]).suffix.lower()
                    if ext in SIDECAR_EXTENSIONS or (ext in AUDIO_EXTENSIONS and (has_raw or has_vid or has_img)):
                        for sync_field in (
                            "shot_time", "shot_date", "shot_dt", "shot_date_obj",
                            "make", "model", "effective_device"
                        ):
                            if sync_field in anchor and anchor[sync_field] is not None:
                                itm[sync_field] = anchor[sync_field]
                        if not itm.get("custom_event") and anchor.get("effective_event") is not None:
                            itm["effective_event"] = anchor.get("effective_event")

            if has_raw and (has_img or has_sidecar):
                group_id = f"pair_{abs(hash(key)) % 10000000:07d}"
                for itm in group_items:
                    ext = Path(itm["source_path"]).suffix.lower()
                    itm["pair_group_id"] = group_id
                    if ext in RAW_EXTENSIONS:
                        itm["pair_role"] = "RAW_PRIMARY"
                    elif ext in IMAGE_EXTENSIONS:
                        itm["pair_role"] = "JPEG_SECONDARY"
                    else:
                        itm["pair_role"] = "SIDECAR"
            elif (has_vid or has_img) and has_sidecar:
                group_id = f"pair_{abs(hash(key)) % 10000000:07d}"
                for itm in group_items:
                    ext = Path(itm["source_path"]).suffix.lower()
                    itm["pair_group_id"] = group_id
                    if ext in VIDEO_EXTENSIONS or ext in IMAGE_EXTENSIONS:
                        itm["pair_role"] = "PRIMARY"
                    else:
                        itm["pair_role"] = "SIDECAR"
            else:
                group_id = f"burst_{abs(hash(key)) % 10000000:07d}"
                for idx, itm in enumerate(group_items):
                    itm["pair_group_id"] = group_id
                    itm["pair_role"] = f"ITEM_{idx + 1}"
        else:
            group_items[0]["pair_group_id"] = None
            group_items[0]["pair_role"] = "SOLO"

    return file_records

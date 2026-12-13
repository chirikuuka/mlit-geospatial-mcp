import math
import re
from datetime import datetime
from pathlib import Path
from typing import ClassVar, Dict, List, Optional

from pydantic import BaseModel, field_validator, model_validator


def _coerce_strict_int(value: object, name: str, min_val: int, max_val: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer, not bool")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, float) and math.isfinite(value) and value.is_integer():
        parsed = int(value)
    else:
        raise ValueError(f"{name} must be an integer between {min_val} and {max_val}")
    if parsed < min_val or parsed > max_val:
        raise ValueError(f"{name} must be between {min_val} and {max_val}")
    return parsed


# リクエストモデル
class coodinatesItem(BaseModel):
    lat: float
    lon: float

    @field_validator("lat")
    @classmethod
    def validate_lat(cls, v: float) -> float:
        if not math.isfinite(v) or v < -90.0 or v > 90.0:
            raise ValueError("lat must be a finite number between -90 and 90")
        return v

    @field_validator("lon")
    @classmethod
    def validate_lon(cls, v: float) -> float:
        if not math.isfinite(v) or v < -180.0 or v > 180.0:
            raise ValueError("lon must be a finite number between -180 and 180")
        return v


class RequestModel(BaseModel):
    coordinates: List[coodinatesItem]
    target_apis: Optional[List[int]] = None
    distance: Optional[int] = 425
    price_classification: Optional[str] = None
    year: Optional[int] = datetime.now().year - 1
    quarter: Optional[int] = None
    language: Optional[str] = None
    division: Optional[List[str]] = ["00", "03", "05", "07", "09", "10", "13", "20"]
    land_price_classification: Optional[str] = None
    use_category_code: Optional[List[str]] = None
    administrative_area_code: Optional[List[str]] = None
    welfare_facility_class_code: Optional[List[str]] = None
    welfare_facility_middle_class_code: Optional[List[str]] = None
    welfare_facility_minor_class_code: Optional[List[str]] = None
    prefecture_code: Optional[List[str]] = None
    district_code: Optional[List[str]] = None
    save_file: Optional[bool] = None
    output_dir: Optional[str] = None

    # 任意設定
    conditional_fields: ClassVar[Dict[str, List[int]]] = {
        "distance": [1, 2, 3, 9, 10, 11, 12, 15, 17, 18, 29],
        "price_classification": [1],
        "year": [1, 2, 3],
        "quarter": [1],
        "language": [1],
        "division": [2],
        "land_price_classification": [3],
        "use_category_code": [3],
        "administrative_area_code": [7, 8, 12, 16, 17, 21, 22, 30],
        "welfare_facility_class_code": [12],
        "welfare_facility_middle_class_code": [12],
        "welfare_facility_minor_class_code": [12],
        "prefecture_code": [19, 21, 22],
        "district_code": [19],
    }

    # target_apisが空なら全指定
    @field_validator("target_apis", mode="before")
    @classmethod
    def default_target_apis(cls, v):
        if not v:
            return [
                1,
                2,
                3,
                4,
                5,
                6,
                7,
                8,
                9,
                10,
                11,
                12,
                13,
                14,
                15,
                16,
                17,
                18,
                19,
                20,
                21,
                22,
                23,
                24,
                25,
                26,
                27,
                28,
                29,
                30,
            ]
        if not isinstance(v, list) or len(v) > 30:
            raise ValueError("target_apis must be a list of at most 30 integer API IDs (1-30)")
        return [_coerce_strict_int(item, "target_apis item", 1, 30) for item in v]

    @field_validator("year", mode="before")
    @classmethod
    def validate_year(cls, v):
        if v is None:
            return v
        return _coerce_strict_int(v, "year", 1995, 2100)

    @field_validator("quarter", mode="before")
    @classmethod
    def validate_quarter(cls, v):
        if v is None:
            return v
        return _coerce_strict_int(v, "quarter", 1, 4)

    # 必須チェック
    @field_validator("output_dir")
    @classmethod
    def validate_output_dir(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        if "\x00" in v or len(v) > 512 or "://" in v:
            raise ValueError("Invalid output_dir")
        stripped = v.strip()
        if stripped.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", stripped):
            raise ValueError("Absolute paths are not allowed in output_dir")
        normalized_parts = [part for part in stripped.replace("\\", "/").split("/") if part]
        if ".." in normalized_parts or ".." in Path(stripped).parts:
            raise ValueError("Path traversal is not allowed in output_dir")
        return stripped

    @field_validator("coordinates")
    @classmethod
    def validate_coordinates(cls, v):
        if not v or len(v) == 0:
            raise ValueError("Please specify one or more coordinates")
        return v

    @model_validator(mode="after")
    def validate_fields(self):
        target_apis_list = self.target_apis or []
        for field_name, required_values in RequestModel.conditional_fields.items():
            if hasattr(self, field_name):
                if not any(v in target_apis_list for v in required_values):
                    setattr(self, field_name, None)
        return self

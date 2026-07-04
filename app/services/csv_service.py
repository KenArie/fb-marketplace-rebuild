"""
CSV Service for FB Marketplace bulk upload.
Parses CSV templates, validates against category JSON schemas.
"""
import csv
import json
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple
from dataclasses import dataclass, field
from datetime import datetime

DATA_DIR = Path.home() / "fb-marketplace-normalized" / "data"
BULK_TEMPLATES_DIR = Path.home() / "fb-marketplace-normalized" / "bulk" / "templates"
MASTER_CSV = Path.home() / "fb-marketplace-normalized" / "bulk" / "master_all_categories.csv"


@dataclass
class CSVValidationError:
    row: int
    field: str
    message: str
    severity: str = "error"  # error | warning


@dataclass
class CSVRow:
    """Represents a single product row from CSV."""
    raw_data: Dict[str, str]
    category: str
    validated_data: Dict[str, Any] = field(default_factory=dict)
    errors: List[CSVValidationError] = field(default_factory=list)
    warnings: List[CSVValidationError] = field(default_factory=list)

    def is_valid(self) -> bool:
        return len([e for e in self.errors if e.severity == "error"]) == 0

    def get_field(self, name: str, default: str = "") -> str:
        # Try exact match first, then case-insensitive
        for k, v in self.raw_data.items():
            if k.lower() == name.lower():
                return v
        return default


@dataclass
class CategorySchema:
    """Schema loaded from category JSON for validation."""
    category: str
    category_type: str  # category | vehicle | property
    entry_point: str
    photo_columns: List[str]
    fields: List[Dict[str, Any]]
    delivery_options: List[str]
    photo_limit: int
    condition_options: List[str] = field(default_factory=list)

    @classmethod
    def from_json_file(cls, json_path: Path) -> "CategorySchema":
        with open(json_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        meta = data["meta"]
        form = data["form"]
        return cls(
            category=meta["category"],
            category_type=meta["type"],
            entry_point=form["entry_point"],
            photo_columns=form["photo_upload"]["columns"],
            fields=form["fields"],
            delivery_options=form.get("delivery_options", []),
            photo_limit=form["photo_limit"],
            condition_options=form.get("condition_options", []),
        )


class CSVService:
    _category_cache: Dict[str, CategorySchema] = {}
    _template_cache: Dict[str, List[str]] = {}  # category -> headers

    @classmethod
    def get_all_categories(cls) -> List[Dict[str, str]]:
        """Get all available categories from JSON files."""
        categories = []
        for f in sorted(DATA_DIR.glob("*.json")):
            try:
                schema = cls.get_category_schema(f.stem)
                categories.append({
                    "id": f.stem,
                    "name": schema.category,
                    "type": schema.category_type,
                    "entry_point": schema.entry_point,
                    "photo_limit": schema.photo_limit,
                })
            except Exception as e:
                print(f"Warning: Failed to load {f}: {e}")
        return categories

    @classmethod
    def get_category_schema(cls, category_id: str) -> CategorySchema:
        """Load and cache category schema from JSON."""
        if category_id not in cls._category_cache:
            json_path = DATA_DIR / f"{category_id}.json"
            if not json_path.exists():
                # Try to find by partial match
                matches = list(DATA_DIR.glob(f"*{category_id}*.json"))
                if matches:
                    json_path = matches[0]
                else:
                    raise ValueError(f"Category '{category_id}' not found")
            cls._category_cache[category_id] = CategorySchema.from_json_file(json_path)
        return cls._category_cache[category_id]

    @classmethod
    def get_template_headers(cls, category_id: str) -> List[str]:
        """Get CSV headers for a category (from template CSV)."""
        if category_id not in cls._template_cache:
            template_path = BULK_TEMPLATES_DIR / f"{category_id}_template.csv"
            if not template_path.exists():
                # Build from schema
                schema = cls.get_category_schema(category_id)
                headers = ["Profile_Akun", "Kategori"]
                if schema.category_type in ["vehicle", "property"]:
                    headers.append("Sub_Kategori")
                headers.append("Entry_Point")
                headers.extend(schema.photo_columns)
                headers.extend([f["name"] for f in schema.fields])
                if schema.delivery_options:
                    headers.extend([opt.replace(" ", "_") for opt in schema.delivery_options])
                headers.extend(["Status_Upload", "Timestamp", "Pesan_Error"])
                cls._template_cache[category_id] = headers
            else:
                with open(template_path, 'r', encoding='utf-8-sig') as f:
                    reader = csv.reader(f)
                    cls._template_cache[category_id] = next(reader)
        return cls._template_cache[category_id]

    @classmethod
    def read_master_categories(cls) -> List[Dict[str, str]]:
        """Read master_all_categories.csv for template download UI."""
        rows = []
        with open(MASTER_CSV, 'r', encoding='utf-8-sig') as f:
            reader = csv.DictReader(f)
            for row in reader:
                rows.append(dict(row))
        return rows

    @classmethod
    def parse_csv_file(cls, file_path: Path) -> Tuple[List[CSVRow], List[str]]:
        """Parse uploaded CSV file, detect category, validate each row."""
        with open(file_path, 'r', encoding='utf-8-sig') as f:
            # Force comma delimiter (FB Marketplace CSVs always use comma)
            f.seek(0)
            reader = csv.DictReader(f, delimiter=',')
            headers = reader.fieldnames or []
            rows = list(reader)

        if not rows:
            return [], headers

        # Detect category from first row
        first_row = rows[0]
        category = first_row.get("Kategori", "").strip()
        if not category:
            # Try to infer from headers
            category = cls._infer_category_from_headers(headers)

        if not category:
            raise ValueError("Cannot determine category - 'Kategori' column missing or empty")

        # Load schema for validation
        try:
            schema = cls.get_category_schema_by_name(category)
            category_id = schema.category_id
        except ValueError:
            # Try fuzzy match
            raise ValueError(f"Unknown category: {category}")

        # Validate each row
        csv_rows = []
        for i, row in enumerate(rows, start=2):  # start=2 (1-indexed + header)
            csv_row = CSVRow(raw_data=row, category=category)
            csv_row = cls._validate_row(csv_row, schema, row_num=i)
            csv_rows.append(csv_row)

        return csv_rows, headers

    @classmethod
    def _infer_category_from_headers(cls, headers: List[str]) -> Optional[str]:
        """Try to infer category from CSV headers."""
        # Check for vehicle-specific headers
        if "Jenis kendaraan" in headers or "Jarak Tempuh" in headers:
            return "Kendaraan"
        if "Jenis_properti" in headers or "Tipe_properti" in headers:
            return "Properti"
        return "Barang"

    @classmethod
    def get_category_schema_by_name(cls, category_name: str) -> CategorySchema:
        """Find schema by category display name."""
        for f in DATA_DIR.glob("*.json"):
            try:
                schema = cls.get_category_schema(f.stem)
                if schema.category.lower() == category_name.lower():
                    schema.category_id = f.stem
                    return schema
            except:
                continue
        raise ValueError(f"Category '{category_name}' not found")

    @classmethod
    def _validate_row(cls, csv_row: CSVRow, schema: CategorySchema, row_num: int) -> CSVRow:
        """Validate a single row against category schema."""
        # Required fields check
        for field_def in schema.fields:
            field_name = field_def["name"]
            required = field_def.get("required", False)
            value = csv_row.get_field(field_name)
            
            if required and not value:
                csv_row.errors.append(CSVValidationError(
                    row=row_num,
                    field=field_name,
                    message=f"Field wajib '{field_name}' kosong",
                    severity="error"
                ))
            
            # Type validation
            if value and field_def.get("type") == "currency":
                try:
                    # Remove currency symbols, dots, commas
                    clean = value.replace("Rp", "").replace(".", "").replace(",", "").strip()
                    int(clean)
                    csv_row.validated_data[field_name] = int(clean)
                except ValueError:
                    csv_row.errors.append(CSVValidationError(
                        row=row_num,
                        field=field_name,
                        message=f"Harga tidak valid: '{value}' (harus angka)",
                        severity="error"
                    ))
            elif value and field_def.get("type") == "number":
                try:
                    csv_row.validated_data[field_name] = int(value)
                except ValueError:
                    csv_row.errors.append(CSVValidationError(
                        row=row_num,
                        field=field_name,
                        message=f"Harus angka: '{value}'",
                        severity="error"
                    ))
            else:
                csv_row.validated_data[field_name] = value

            # Enum validation
            if value and field_def.get("options"):
                valid_options = [opt.lower() for opt in field_def["options"]]
                if value.lower() not in valid_options:
                    csv_row.warnings.append(CSVValidationError(
                        row=row_num,
                        field=field_name,
                        message=f"Nilai '{value}' mungkin tidak valid. Opsi: {field_def['options']}",
                        severity="warning"
                    ))

        # Validate photos
        photo_count = 0
        for photo_col in schema.photo_columns:
            val = csv_row.get_field(photo_col)
            if val and val.strip():
                photo_count += 1
                # Check file exists if path
                if not val.startswith("http"):
                    path = Path(val)
                    if not path.is_absolute():
                        path = Path(__file__).resolve().parent.parent.parent / "photos" / val
                    if not path.exists():
                        csv_row.warnings.append(CSVValidationError(
                            row=row_num,
                            field=photo_col,
                            message=f"File foto tidak ditemukan: {val}",
                            severity="warning"
                        ))

        if photo_count == 0:
            csv_row.warnings.append(CSVValidationError(
                row=row_num,
                field="Foto_1",
                message="Minimal 1 foto diperlukan",
                severity="warning"
            ))
        elif photo_count > schema.photo_limit:
            csv_row.warnings.append(CSVValidationError(
                row=row_num,
                field=f"Foto_{photo_count}",
                message=f"Melebihi batas foto ({schema.photo_limit})",
                severity="warning"
            ))

        # Validate delivery options
        for opt in schema.delivery_options:
            col = opt.replace(" ", "_")
            val = csv_row.get_field(col)
            if val:
                csv_row.validated_data[col] = val.lower() in ["true", "1", "ya", "yes", "on"]

        # Store raw photos for later upload
        csv_row.validated_data["_photos"] = [
            csv_row.get_field(col) for col in schema.photo_columns
            if csv_row.get_field(col) and csv_row.get_field(col).strip()
        ]
        csv_row.validated_data["_category_schema"] = schema
        csv_row.validated_data["_category_id"] = schema.category_id if hasattr(schema, 'category_id') else None

        return csv_row

    @classmethod
    def generate_template_csv(cls, category_ids: List[str], output_path: Path) -> int:
        """Generate combined CSV template for multiple categories."""
        all_headers = []
        sample_rows = []

        for cat_id in category_ids:
            try:
                schema = cls.get_category_schema(cat_id)
                schema.category_id = cat_id
                headers = cls.get_template_headers(cat_id)
                
                if not all_headers:
                    all_headers = headers
                
                # Create sample row
                row = [""] * len(all_headers)
                row[all_headers.index("Profile_Akun")] = "[nama_akun_facebook]"
                row[all_headers.index("Kategori")] = schema.category
                if "Sub_Kategori" in all_headers:
                    row[all_headers.index("Sub_Kategori")] = "[sub_kategori]"
                row[all_headers.index("Entry_Point")] = schema.entry_point
                
                for i, photo_col in enumerate(schema.photo_columns):
                    if photo_col in all_headers:
                        row[all_headers.index(photo_col)] = f"[path/foto_{i+1}.jpg]"
                
                for field_def in schema.fields:
                    fname = field_def["name"]
                    if fname in all_headers:
                        if field_def.get("type") == "combobox" and field_def.get("options"):
                            row[all_headers.index(fname)] = field_def["options"][0]
                        elif field_def.get("type") == "currency":
                            row[all_headers.index(fname)] = "150000"
                        elif field_def.get("required"):
                            row[all_headers.index(fname)] = f"[isi_{fname.lower().replace(' ', '_')}]"
                
                for opt in schema.delivery_options:
                    col = opt.replace(" ", "_")
                    if col in all_headers:
                        row[all_headers.index(col)] = "FALSE"
                
                # Status columns
                for col in ["Status_Upload", "Timestamp", "Pesan_Error"]:
                    if col in all_headers:
                        if col == "Timestamp":
                            row[all_headers.index(col)] = datetime.now().isoformat()
                        else:
                            row[all_headers.index(col)] = ""
                
                sample_rows.append(row)
            except Exception as e:
                print(f"Warning: Failed to process {cat_id}: {e}")

        with open(output_path, 'w', encoding='utf-8-sig', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(all_headers)
            writer.writerows(sample_rows)

        return len(sample_rows)
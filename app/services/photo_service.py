"""
Photo Service - Enhanced for Day 7: Drag-drop upload, ImageHash dedup, multi-photo per listing.
"""
import hashlib
import io
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple

from PIL import Image, ImageFile
# from imagehash import phash, dhash, average_hash  # Optional - fallback to simple hash

ImageFile.LOAD_TRUNCATED_IMAGES = True

from app.database import get_connection


class PhotoService:
    """Enhanced photo management with dedup and multi-photo support."""

    def __init__(self):
        self.BASE_DIR = Path(__file__).parent.parent.parent / "data" / "validated"
        self.PHOTOS_DIR = self.BASE_DIR / "photos"
        self.THUMBS_DIR = self.PHOTOS_DIR / "thumbnails"
        self.PHOTOS_DIR.mkdir(exist_ok=True)
        self.THUMBS_DIR.mkdir(exist_ok=True)

    # ============================================================
    # CORE: Image Hash (Perceptual Dedup)
    # ============================================================
    @staticmethod
    def compute_phash(image: Image.Image) -> str:
        """Compute perceptual hash (pHash) for dedup. Fallback to simple hash if imagehash not available."""
        try:
            from imagehash import phash
            return str(phash(image))
        except ImportError:
            # Fallback: simple MD5 of resized image
            img = image.resize((16, 16), Image.Resampling.LANCZOS).convert('L')
            return hashlib.md5(img.tobytes()).hexdigest()

    @staticmethod
    def compute_dhash(image: Image.Image) -> str:
        """Compute difference hash (dHash) - good for near-duplicate detection."""
        try:
            from imagehash import dhash
            return str(dhash(image))
        except ImportError:
            img = image.resize((9, 8), Image.Resampling.LANCZOS).convert('L')
            return hashlib.md5(img.tobytes()).hexdigest()

    @staticmethod
    def hamming_distance(hash1: str, hash2: str) -> int:
        """Calculate Hamming distance between two hex hashes."""
        if len(hash1) != len(hash2):
            return 999
        return sum(c1 != c2 for c1, c2 in zip(hash1, hash2))

    def is_duplicate(self, new_hash: str, threshold: int = 5) -> Optional[Dict]:
        """Check if photo is duplicate against existing DB via hash."""
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id, filename, phash, dhash FROM photos WHERE phash IS NOT NULL")
            for row in cursor.fetchall():
                dist_p = self.hamming_distance(new_hash, row['phash']) if row['phash'] else 999
                dist_d = self.hamming_distance(new_hash, row['dhash']) if row['dhash'] else 999
                if dist_p <= threshold or dist_d <= threshold:
                    return dict(row)
        return None

    # ============================================================
    # UPLOAD & STORAGE
    # ============================================================
    def upload_photo(
        self,
        file_bytes: bytes,
        listing_id: Optional[int] = None,
        account_id: Optional[int] = None,
        original_filename: str = "photo.jpg"
    ) -> Dict[str, Any]:
        """Upload photo: validate, dedup, save variants, return metadata."""
        # 1. Open & validate image
        try:
            img = Image.open(io.BytesIO(file_bytes))
            img.verify()
            img = Image.open(io.BytesIO(file_bytes))  # Reopen after verify
        except Exception as e:
            return {"success": False, "error": f"Invalid image: {e}"}

        # 2. Compute hashes
        phash_val = self.compute_phash(img)
        dhash_val = self.compute_dhash(img)

        # 3. Check duplicate
        existing = self.is_duplicate(phash_val, threshold=5)
        if existing:
            return {
                "success": False,
                "duplicate": True,
                "existing_photo": existing,
                "message": "Duplicate photo detected (perceptual hash match)"
            }

        # 4. Generate unique filename
        ext = Path(original_filename).suffix.lower() or ".jpg"
        if ext not in ['.jpg', '.jpeg', '.png', '.webp']:
            ext = '.jpg'
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        name_hash = hashlib.md5(file_bytes).hexdigest()[:8]
        filename = f"{timestamp}_{name_hash}{ext}"

        # 5. Save original
        orig_path = self.PHOTOS_DIR / filename
        img.save(orig_path, quality=95, optimize=True)

        # 6. Generate thumbnail (160x160 WebP)
        thumb_img = img.resize((160, 160), Image.Resampling.LANCZOS)
        thumb_filename = f"thumb_{filename.rsplit('.',1)[0]}.webp"
        thumb_path = self.THUMBS_DIR / thumb_filename
        thumb_img.save(thumb_path, "WEBP", quality=80, method=6)

        # 7. Generate medium variant (800px max)
        med_img = img.copy()
        med_img.thumbnail((800, 800), Image.Resampling.LANCZOS)
        med_filename = f"med_{filename.rsplit('.',1)[0]}.webp"
        med_path = self.PHOTOS_DIR / med_filename
        med_img.save(med_path, "WEBP", quality=85, method=6)

        # 8. Save to DB
        photo_id = self._save_to_db(
            filename=filename,
            original_filename=original_filename,
            phash=phash_val,
            dhash=dhash_val,
            width=img.width,
            height=img.height,
            size_bytes=len(file_bytes),
            listing_id=listing_id,
            account_id=account_id,
            thumb_path=f"thumbnails/{thumb_filename}",
            med_path=med_filename,
        )

        return {
            "success": True,
            "photo_id": photo_id,
            "filename": filename,
            "thumb_url": f"/static/thumbnails/{thumb_filename}",
            "med_url": f"/static/{med_filename}",
            "width": img.width,
            "height": img.height,
            "size_bytes": len(file_bytes),
        }

    def _save_to_db(self, **kwargs) -> int:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO photos (
                    filename, original_filename, phash, dhash,
                    width, height, size_bytes,
                    listing_id, account_id,
                    thumb_path, med_path,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                kwargs['filename'],
                kwargs['original_filename'],
                kwargs['phash'],
                kwargs['dhash'],
                kwargs['width'],
                kwargs['height'],
                kwargs['size_bytes'],
                kwargs.get('listing_id'),
                kwargs.get('account_id'),
                kwargs.get('thumb_path'),
                kwargs.get('med_path'),
                datetime.now().isoformat()
            ))
            conn.commit()
            return cursor.lastrowid

    # ============================================================
    # LISTING INTEGRATION
    # ============================================================
    def add_photos_to_listing(self, listing_id: int, photo_ids: List[int]) -> int:
        """Attach photos to a listing."""
        with get_connection() as conn:
            cursor = conn.cursor()
            count = 0
            for pid in photo_ids:
                cursor.execute(
                    "UPDATE photos SET listing_id = ? WHERE id = ? AND listing_id IS NULL",
                    (listing_id, pid)
                )
                if cursor.rowcount > 0:
                    count += 1
            conn.commit()
        return count

    def get_listing_photos(self, listing_id: int) -> List[Dict]:
        """Get all photos for a listing."""
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, filename, original_filename, width, height, size_bytes,
                       thumb_path, med_path, created_at
                FROM photos
                WHERE listing_id = ?
                ORDER BY created_at DESC
            """, (listing_id,))
            return [dict(row) for row in cursor.fetchall()]

    def delete_photo(self, photo_id: int) -> bool:
        """Delete photo and its files."""
        with get_connection() as conn:
            cursor = conn.cursor()
            # Get file info first
            cursor.execute("SELECT filename, thumb_path, med_path FROM photos WHERE id = ?", (photo_id,))
            row = cursor.fetchone()
            if not row:
                return False

            # Delete files
            for path in [row['filename'], row['thumb_path'], row['med_path']]:
                full = self.PHOTOS_DIR / path if not path.startswith('thumbnails/') else self.THUMBS_DIR / path.replace('thumbnails/', '')
                if full.exists():
                    full.unlink()

            # Delete DB record
            cursor.execute("DELETE FROM photos WHERE id = ?", (photo_id,))
            conn.commit()
            return cursor.rowcount > 0

    # ============================================================
    # DEDUP SCAN
    # ============================================================
    def scan_duplicates(self, threshold: int = 5) -> List[Dict]:
        """Scan all photos for duplicates."""
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id, filename, phash, dhash FROM photos WHERE phash IS NOT NULL")
            photos = [dict(row) for row in cursor.fetchall()]

        duplicates = []
        for i, p1 in enumerate(photos):
            for p2 in photos[i+1:]:
                dp = self.hamming_distance(p1['phash'], p2['phash']) if p1['phash'] and p2['phash'] else 999
                dd = self.hamming_distance(p1['dhash'], p2['dhash']) if p1['dhash'] and p2['dhash'] else 999
                if dp <= threshold or dd <= threshold:
                    duplicates.append({
                        "photo1": {"id": p1['id'], "filename": p1['filename']},
                        "photo2": {"id": p2['id'], "filename": p2['filename']},
                        "phash_distance": dp,
                        "dhash_distance": dd,
                    })
        return duplicates

    # ============================================================
    # LIST / CRUD
    # ============================================================
    def get_all(self, account_id: Optional[int] = None, listing_id: Optional[int] = None) -> List[Dict]:
        with get_connection() as conn:
            cursor = conn.cursor()
            query = "SELECT * FROM photos WHERE 1=1"
            params = []
            if account_id:
                query += " AND account_id = ?"
                params.append(account_id)
            if listing_id:
                query += " AND listing_id = ?"
                params.append(listing_id)
            query += " ORDER BY created_at DESC"
            cursor.execute(query, params)
            return [dict(row) for row in cursor.fetchall()]

    def get_by_id(self, photo_id: int) -> Optional[Dict]:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM photos WHERE id = ?", (photo_id,))
            row = cursor.fetchone()
            return dict(row) if row else None


# Global instance
photo_service = PhotoService()
"""
AI Tools Service - Single LLM micro-skills for FB Marketplace.
Supports: title generation, description generation, price suggestion, category suggestion.
Uses configurable provider/model via settings.
"""
import json
import os
import asyncio
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Any, Callable
from dataclasses import dataclass, asdict
from enum import Enum

import httpx

from app.database import get_connection


class AIProvider(str, Enum):
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    OLLAMA = "ollama"
    OPENROUTER = "openrouter"


@dataclass
class AISettings:
    provider: str = "openrouter"
    model: str = "anthropic/claude-3.5-sonnet"
    api_key: str = ""
    base_url: str = "https://openrouter.ai/api/v1"
    temperature: float = 0.7
    max_tokens: int = 2048
    timeout: int = 60


@dataclass
class SkillResult:
    success: bool
    output: str = ""
    error: str = ""
    tokens_used: int = 0
    cost_usd: float = 0.0


class AIService:
    """Single LLM service for all AI micro-skills."""

    def __init__(self):
        self.settings = self._load_settings()
        self._client: Optional[httpx.AsyncClient] = None

    def _load_settings(self) -> AISettings:
        """Load AI settings from database."""
        defaults = AISettings()
        try:
            with get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT key, value FROM settings WHERE key LIKE 'ai_%'")
                rows = cursor.fetchall()
                settings_dict = {row['key']: row['value'] for row in rows}
                
                if settings_dict:
                    return AISettings(
                        provider=settings_dict.get('ai_provider', defaults.provider),
                        model=settings_dict.get('ai_model', defaults.model),
                        api_key=settings_dict.get('ai_api_key', defaults.api_key),
                        base_url=settings_dict.get('ai_base_url', defaults.base_url),
                        temperature=float(settings_dict.get('ai_temperature', defaults.temperature)),
                        max_tokens=int(settings_dict.get('ai_max_tokens', defaults.max_tokens)),
                        timeout=int(settings_dict.get('ai_timeout', defaults.timeout)),
                    )
        except Exception:
            pass
        return defaults

    def save_settings(self, settings: AISettings) -> bool:
        """Save AI settings to database."""
        try:
            with get_connection() as conn:
                cursor = conn.cursor()
                settings_dict = asdict(settings)
                for key, value in settings_dict.items():
                    cursor.execute(
                        "INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
                        (f"ai_{key}", str(value), datetime.now().isoformat())
                    )
                conn.commit()
            self.settings = settings
            self._client = None  # Force recreate client
            return True
        except Exception as e:
            print(f"Save AI settings error: {e}")
            return False

    def _get_client(self) -> httpx.AsyncClient:
        """Get or create HTTP client."""
        if self._client is None or self._client.is_closed:
            headers = {
                "Content-Type": "application/json",
            }
            # Only add Authorization header if API key is set
            if self.settings.api_key:
                headers["Authorization"] = f"Bearer {self.settings.api_key}"
            self._client = httpx.AsyncClient(
                base_url=self.settings.base_url,
                headers=headers,
                timeout=self.settings.timeout
            )
        return self._client

    async def close(self):
        """Close HTTP client."""
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    # ============================================================
    # CORE: LLM CALL
    # ============================================================
    async def call_llm(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        json_mode: bool = False
    ) -> SkillResult:
        """Call LLM with given prompts."""
        # If no API key, return mock response for testing
        if not self.settings.api_key:
            return SkillResult(
                success=True,
                output=self._get_mock_response(system_prompt, user_prompt, json_mode),
                tokens_used=0,
                cost_usd=0.0
            )
        
        try:
            client = self._get_client()
            
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ]
            
            payload = {
                "model": self.settings.model,
                "messages": messages,
                "temperature": temperature if temperature is not None else self.settings.temperature,
                "max_tokens": max_tokens if max_tokens is not None else self.settings.max_tokens,
            }
            
            if json_mode:
                payload["response_format"] = {"type": "json_object"}

            resp = await client.post("/chat/completions", json=payload)
            resp.raise_for_status()
            data = resp.json()

            choice = data["choices"][0]
            output = choice["message"]["content"]
            
            # Estimate tokens and cost
            usage = data.get("usage", {})
            total_tokens = usage.get("total_tokens", 0)
            
            # Rough cost estimation (OpenRouter pricing varies)
            cost = self._estimate_cost(total_tokens)

            return SkillResult(
                success=True,
                output=output,
                tokens_used=total_tokens,
                cost_usd=cost
            )

        except httpx.HTTPStatusError as e:
            return SkillResult(success=False, error=f"HTTP {e.response.status_code}: {e.response.text}")
        except Exception as e:
            return SkillResult(success=False, error=str(e))

    def _estimate_cost(self, tokens: int) -> float:
        """Rough cost estimation based on model."""
        # Very rough estimates per 1K tokens
        model_costs = {
            "claude-3.5-sonnet": 0.003,
            "claude-3-opus": 0.015,
            "gpt-4o": 0.005,
            "gpt-4o-mini": 0.00015,
            "gpt-3.5-turbo": 0.0005,
        }
        
        for model_key, cost_per_1k in model_costs.items():
            if model_key in self.settings.model.lower():
                return (tokens / 1000) * cost_per_1k
        return 0.0  # Unknown model

    def _get_mock_response(self, system_prompt: str = "", user_prompt: str = "", json_mode: bool = False) -> str:
        """Generate mock response for testing without API key."""
        import json
        
        # Analyze prompts to determine which skill is being called
        system_lower = system_prompt.lower()
        user_lower = user_prompt.lower()
        combined = (system_prompt + " " + user_prompt).lower()
        
        if json_mode:
            # Check specific keywords in priority order (most specific first)
            # Optimasi/optimize first (most specific)
            if "optimasi" in combined or "optimize" in combined:
                return json.dumps({
                    "score_total": 75,
                    "title": {"score": 80, "saran": "Tambahkan brand & spesifikasi utama"},
                    "description": {"score": 70, "saran": "Tambahkan spesifikasi detail & kelengkapan"},
                    "price": {"score": 85, "saran": "Harga kompetitif untuk kondisi ini"},
                    "keywords": {"score": 60, "saran": "Tambahkan keyword: brand, tipe, kondisi"},
                    "photos": {"score": 0, "saran": "Butuh minimal 5 foto: depan, belakang, detail, kemasan, aksesoris"}
                }, ensure_ascii=False)
            
            # Title/judul should be checked BEFORE category since title prompts often mention kategori
            if "judul" in combined or "title" in combined:
                return json.dumps({
                    "titles": [
                        "iPhone 13 Pro Max 256GB Baru - Garansi Resmi",
                        "Apple iPhone 13 Pro Max 256GB - Warranty Official", 
                        "iPhone 13 Pro Max 256GB - Graphite - Baru"
                    ]
                }, ensure_ascii=False)
            
            # Tag/tags should be checked BEFORE category/description since tag prompts often mention both
            if "tag" in combined or "tags" in combined:
                return json.dumps({
                    "tags": ["iPhone", "13 Pro Max", "256GB", "Graphite", "Baru", "Garansi Resmi", "5G", "Apple"]
                }, ensure_ascii=False)
            
            # Check system_prompt specifically for skill identification
            # Category skill system_prompt has "kategori" but not "deskripsi"
            # Description skill system_prompt has "deskripsi" but not "kategori"
            if "kategori" in system_lower or "category" in system_lower:
                if "deskripsi" not in system_lower and "description" not in system_lower:
                    return json.dumps({
                        "kategori_utama": "Elektronik > Ponsel & Aksesoris",
                        "sub_kategori": "Ponsel",
                        "confidence": 0.95,
                        "alternatif": ["Elektronik > Aksesoris Ponsel"]
                    }, ensure_ascii=False)
            
            if "harga" in combined or "price" in combined:
                return json.dumps({
                    "harga_min": 12000000,
                    "harga_max": 15000000,
                    "harga_rekomendasi": 13500000,
                    "alasan": "Harga kompetitif untuk kondisi baru dengan garansi resmi. Harga pasar 12-15jt untuk kondisi serupa."
                }, ensure_ascii=False)
            
            # Description should be checked AFTER category for category skill, but BEFORE for description skill
            # Check system_prompt to disambiguate
            if "deskripsi" in combined or "description" in combined:
                if "kategori" not in system_lower and "category" not in system_lower:
                    return json.dumps({
                        "description": "iPhone 13 Pro Max 256GB Graphite - Baru, masih segel, garansi resmi Apple Indonesia 1 tahun. Layar Super Retina XDR 6.7 inch, Chip A15 Bionic, Kamera Triple 12MP Pro, 5G Ready, Face ID, MagSafe. Kondisi 100% baru, belum pernah dipakai. Full set: Unit, Charger 20W, Kabel Lightning, Box, Sim Ejector, Manual. Harga final, tidak nego. Kirim dari Jakarta dengan packaging aman."
                    }, ensure_ascii=False)
            
            # Default fallback
            return json.dumps({
                "titles": ["iPhone 13 Pro Max 256GB Baru - Garansi Resmi"],
                "description": "Mock description",
                "harga_min": 12000000,
                "harga_max": 15000000,
                "harga_rekomendasi": 13500000
            }, ensure_ascii=False)
        else:
            return "Mock AI response - configure API key in settings to use real AI"

    # ============================================================
    # MICRO-SKILLS
    # ============================================================
    
    SKILL_GENERATE_TITLE = "generate_title"
    SKILL_GENERATE_DESCRIPTION = "generate_description"
    SKILL_SUGGEST_PRICE = "suggest_price"
    SKILL_SUGGEST_CATEGORY = "suggest_category"
    SKILL_OPTIMIZE_LISTING = "optimize_listing"
    SKILL_GENERATE_TAGS = "generate_tags"

    async def generate_title(
        self,
        product_name: str,
        category: str = "",
        brand: str = "",
        condition: str = "Baru",
        keywords: List[str] = None,
        max_length: int = 100
    ) -> SkillResult:
        """Generate catchy FB Marketplace title."""
        keywords_str = ", ".join(keywords) if keywords else ""
        
        system = """Anda adalah expert copywriter untuk Facebook Marketplace Indonesia.
Tugas: Buat judul yang menarik, SEO-friendly, dan sesuai kebijakan FB Marketplace.
Aturan:
- Maksimal 100 karakter
- Gunakan format: [Brand] [Nama Produk] [Key Specs] [Kondisi]
- Hindari: ALL CAPS, simbol berlebihan, kata "TERBARU/TERLARIS" (boleh "Baru")
- Language: Bahasa Indonesia"""

        user = f"""Produk: {product_name}
Kategori: {category}
Brand: {brand}
Kondisi: {condition}
Keywords: {keywords_str}
Maksimal panjang: {max_length} karakter

Buat 3 opsi judul berbeda, format JSON:
{{"titles": ["judul 1", "judul 2", "judul 3"]}}"""

        result = await self.call_llm(system, user, json_mode=True, temperature=0.7)
        
        if result.success:
            try:
                parsed = json.loads(result.output)
                # Validate and clean
                titles = [t[:100].strip() for t in parsed.get("titles", [])[:3]]
                result.output = json.dumps({"titles": titles}, ensure_ascii=False)
            except json.JSONDecodeError:
                result.success = False
                result.error = "Failed to parse JSON response"
        
        return result

    async def generate_description(
        self,
        product_name: str,
        category: str = "",
        brand: str = "",
        specs: Dict[str, str] = None,
        condition: str = "Baru",
        features: List[str] = None,
        includes: List[str] = None,
        tone: str = "professional"
    ) -> SkillResult:
        """Generate detailed FB Marketplace description."""
        specs_str = "\n".join([f"- {k}: {v}" for k, v in (specs or {}).items()])
        features_str = "\n".join([f"✓ {f}" for f in (features or [])])
        includes_str = "\n".join([f"📦 {i}" for i in (includes or [])])
        
        tone_instructions = {
            "professional": "Formal, informatif, percaya diri",
            "friendly": "Ramah, santai, personal",
            "persuasive": "Meyakinkan, highlight benefit, call-to-action",
            "minimalist": "Singkat, padat, hanya info penting"
        }
        
        system = f"""Anda adalah expert copywriter Facebook Marketplace Indonesia.
Tulis deskripsi produk yang lengkap, jujur, dan menarik pembeli.
Tone: {tone_instructions.get(tone, tone_instructions["professional"])}
Struktur:
1. Hook pembuka (1-2 kalimat)
2. Spesifikasi utama (bullet points)
3. Fitur unggulan (bullet points)
4. Kondisi & kelengkapan
5. Call-to-action & info kontak
Language: Bahasa Indonesia, natural, tidak kaku"""

        user = f"""Produk: {product_name}
Kategori: {category}
Brand: {brand}
Kondisi: {condition}

Spesifikasi:
{specs_str or "- (tidak ada)"}

Fitur Unggulan:
{features_str or "- (tidak ada)"}

Kelengkapan:
{includes_str or "- Unit saja"}

Buat deskripsi lengkap, format JSON:
{{"description": "deskripsi lengkap di sini..."}}"""

        result = await self.call_llm(system, user, json_mode=True, temperature=0.7)
        
        if result.success:
            try:
                parsed = json.loads(result.output)
                desc = parsed.get("description", "")
                if isinstance(desc, dict):
                    # If LLM returns nested object, extract string value
                    desc = desc.get("content", desc.get("text", json.dumps(desc, ensure_ascii=False)))
                elif not isinstance(desc, str):
                    desc = str(desc)
                result.output = json.dumps({"description": desc.strip()}, ensure_ascii=False)
            except json.JSONDecodeError:
                result.success = False
                result.error = "Failed to parse description JSON"
        
        return result

    async def suggest_price(
        self,
        product_name: str,
        category: str = "",
        brand: str = "",
        condition: str = "Baru",
        original_price: int = 0,
        specs: Dict[str, str] = None,
        age_months: int = 0
    ) -> SkillResult:
        """Suggest competitive price for FB Marketplace."""
        specs_str = "\n".join([f"- {k}: {v}" for k, v in (specs or {}).items()])
        
        system = """Anda adalah expert pricing untuk Facebook Marketplace Indonesia.
Beri saran harga yang kompetitif, realistis, dan menarik pembeli.
Pertimbangkan: kondisi, usia, harga original, spesifikasi, harga pasar terkini.
Format JSON dengan alasan singkat."""

        user = f"""Produk: {product_name}
Kategori: {category}
Brand: {brand}
Kondisi: {condition}
Harga Original: Rp{original_price:,}
Usia: {age_months} bulan
Spesifikasi:
{specs_str or "- (tidak ada)"}

Beri saran dalam JSON:
{{
  "harga_min": 1000000,
  "harga_max": 1500000,
  "harga_rekomendasi": 1250000,
  "alasan": "Alasan singkat..."
}}"""

        return await self.call_llm(system, user, json_mode=True, temperature=0.3)

    async def suggest_category(
        self,
        product_name: str,
        category: str = "",
        brand: str = ""
    ) -> SkillResult:
        """Suggest FB Marketplace category."""
        system = """Anda tahu kategori Facebook Marketplace Indonesia.
Pilih kategori yang paling tepat dari daftar resmi FB Marketplace.
Format JSON dengan confidence score."""

        user = f"""Produk: {product_name}
Deskripsi: {category}
Brand: {brand}

Kategori FB Marketplace utama:
- Elektronik > Ponsel & Aksesoris
- Elektronik > Laptop & Aksesoris
- Elektronik > Kamera & Foto
- Elektronik > Audio & Video
- Fashion > Pria > Pakaian
- Fashion > Wanita > Pakaian
- Fashion > Sepatu
- Rumah Tangga > Perabotan
- Rumah Tangga > Dekorasi
- Hobi & Koleksi
- Olahraga & Outdoor
- Otomotif > Motor
- Otomotif > Mobil
- Properti

Format JSON:
{{
  "kategori_utama": "Elektronik > Ponsel & Aksesoris",
  "sub_kategori": "Ponsel",
  "confidence": 0.95,
  "alternatif": ["Elektronik > Aksesoris Ponsel"]
}}"""

        return await self.call_llm(system, user, json_mode=True, temperature=0.2)

    async def generate_tags(
        self,
        product_name: str,
        category: str = "",
        description: str = ""
    ) -> SkillResult:
        """Generate search tags for FB Marketplace listing."""
        system = """Generate relevant search tags for FB Marketplace SEO.
Max 10 tags, Indonesian language, relevant to product."""

        user = f"""Produk: {product_name}
Kategori: {category}
Deskripsi: {description[:500]}

Format JSON:
{{"tags": ["tag1", "tag2", ...]}}"""

        return await self.call_llm(system, user, json_mode=True, temperature=0.3)

    async def optimize_listing(
        self,
        title: str,
        description: str,
        price: int,
        category: str = ""
    ) -> SkillResult:
        """Analyze and optimize existing listing."""
        system = """Analisis listing FB Marketplace dan berikan saran optimasi.
Fokus: SEO title, deskripsi lengkap, harga, keyword, foto.
Format JSON dengan score dan saran per komponen."""

        user = f"""Judul: {title}
Deskripsi: {description[:1000]}
Harga: Rp{price:,}
Kategori: {category}

Format JSON:
{{
  "score_total": 75,
  "title": {{"score": 80, "saran": "Tambahkan brand & spesifikasi utama"}},
  "description": {{"score": 70, "saran": "Tambahkan spesifikasi detail & kelengkapan"}},
  "price": {{"score": 85, "saran": "Harga kompetitif untuk kondisi ini"}},
  "keywords": {{"score": 60, "saran": "Tambahkan keyword: brand, tipe, kondisi"}},
  "photos": {{"score": 0, "saran": "Butuh minimal 5 foto: depan, belakang, detail, kemasan, aksesoris"}}
}}"""

        return await self.call_llm(system, user, json_mode=True, temperature=0.3)


# Global instance
ai_service = AIService()
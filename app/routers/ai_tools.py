from fastapi import APIRouter, HTTPException, Query, Request, Form, Body
from fastapi.responses import StreamingResponse, JSONResponse, Response
from typing import List, Optional, Dict, Any
from pydantic import BaseModel
import json

from app.services.ai_service import ai_service
from app.templates_config import templates
from app.database import get_connection


router = APIRouter(prefix="/api/ai", tags=["ai"])


# Pydantic Models
class TitleRequest(BaseModel):
    product_name: str
    category: str = ""
    brand: str = ""
    condition: str = "Baru"
    keywords: List[str] = []
    max_length: int = 100


class DescriptionRequest(BaseModel):
    product_name: str
    category: str = ""
    brand: str = ""
    specs: Dict[str, str] = {}
    condition: str = "Baru"
    features: List[str] = []
    includes: List[str] = []
    tone: str = "professional"


class PriceRequest(BaseModel):
    product_name: str
    category: str = ""
    brand: str = ""
    condition: str = "Baru"
    original_price: int = 0
    specs: Dict[str, str] = {}
    age_months: int = 0


class CategoryRequest(BaseModel):
    product_name: str
    description: str = ""
    brand: str = ""


class TagsRequest(BaseModel):
    product_name: str
    category: str = ""
    description: str = ""


class OptimizeRequest(BaseModel):
    title: str
    description: str
    price: int
    category: str = ""


class SettingsRequest(BaseModel):
    provider: str
    model: str
    api_key: str
    base_url: str = ""
    temperature: float = 0.7
    max_tokens: int = 2048
    timeout: int = 60


@router.get("/settings")
async def get_ai_settings():
    """Get current AI settings."""
    from app.services.ai_service import ai_service
    return {
        "provider": ai_service.settings.provider,
        "model": ai_service.settings.model,
        "api_key": "***" if ai_service.settings.api_key else "",
        "base_url": ai_service.settings.base_url,
        "temperature": ai_service.settings.temperature,
        "max_tokens": ai_service.settings.max_tokens,
        "timeout": ai_service.settings.timeout,
    }


@router.post("/settings")
async def save_ai_settings(settings: SettingsRequest):
    """Save AI settings."""
    from app.services.ai_service import ai_service, AISettings
    settings_obj = AISettings(**settings.dict())
    success = ai_service.save_settings(settings_obj)
    if success:
        return {"success": True, "message": "Settings saved"}
    raise HTTPException(status_code=500, detail="Failed to save settings")


@router.post("/test-connection")
async def test_connection():
    """Test AI connection."""
    from app.services.ai_service import ai_service
    result = await ai_service.call_llm(
        "You are a test assistant.",
        "Reply with 'OK' if you can hear me.",
        max_tokens=10
    )
    return {"success": result.success, "response": result.output if result.success else result.error}


# Micro-skills Endpoints
@router.post("/skills/generate-title")
async def skill_generate_title(request: TitleRequest):
    """Generate marketplace title."""
    result = await ai_service.generate_title(
        product_name=request.product_name,
        category=request.category,
        brand=request.brand,
        condition=request.condition,
        keywords=request.keywords,
        max_length=request.max_length
    )
    if not result.success:
        raise HTTPException(status_code=500, detail=result.error)
    return {"titles": json.loads(result.output).get("titles", [])}


@router.post("/skills/generate-description")
async def skill_generate_description(request: DescriptionRequest):
    """Generate product description."""
    result = await ai_service.generate_description(
        product_name=request.product_name,
        category=request.category,
        brand=request.brand,
        specs=request.specs,
        condition=request.condition,
        features=request.features,
        includes=request.includes,
        tone=request.tone
    )
    if not result.success:
        raise HTTPException(status_code=500, detail=result.error)
    return {"description": json.loads(result.output).get("description", "")}


@router.post("/skills/suggest-price")
async def skill_suggest_price(request: PriceRequest):
    """Suggest competitive price."""
    result = await ai_service.suggest_price(
        product_name=request.product_name,
        category=request.category,
        brand=request.brand,
        condition=request.condition,
        original_price=request.original_price,
        specs=request.specs,
        age_months=request.age_months
    )
    if not result.success:
        raise HTTPException(status_code=500, detail=result.error)
    return json.loads(result.output)


@router.post("/skills/suggest-category")
async def skill_suggest_category(request: CategoryRequest):
    """Suggest FB Marketplace category."""
    result = await ai_service.suggest_category(
        product_name=request.product_name,
        category=request.description,
        brand=request.brand
    )
    if not result.success:
        raise HTTPException(status_code=500, detail=result.error)
    return json.loads(result.output)


@router.post("/skills/generate-tags")
async def skill_generate_tags(request: TagsRequest):
    """Generate search tags."""
    result = await ai_service.generate_tags(
        product_name=request.product_name,
        category=request.category,
        description=request.description
    )
    if not result.success:
        raise HTTPException(status_code=500, detail=result.error)
    return {"tags": json.loads(result.output).get("tags", [])}


@router.post("/skills/optimize-listing")
async def skill_optimize_listing(request: OptimizeRequest):
    """Analyze and optimize existing listing."""
    result = await ai_service.optimize_listing(
        title=request.title,
        description=request.description,
        price=request.price,
        category=request.category
    )
    if not result.success:
        raise HTTPException(status_code=500, detail=result.error)
    return json.loads(result.output)


# Batch processing
@router.post("/skills/batch-generate")
async def batch_generate(
    listing_ids: List[int] = Body(...),
    skills: List[str] = Body(["title", "description", "tags"])
):
    """Batch generate AI content for multiple listings."""
    from app.services.listing_service import listing_service
    
    results = {}
    for lid in listing_ids:
        listing = listing_service.get_listing(lid)
        if not listing:
            results[lid] = {"error": "Listing not found"}
            continue
        
        item_results = {}
        
        if "title" in skills:
            r = await ai_service.generate_title(
                product_name=listing.title,
                category=listing.category,
                condition=listing.status
            )
            if r.success:
                titles = json.loads(r.output).get("titles", [])
                item_results["title"] = titles[0] if titles else ""
        
        if "description" in skills:
            r = await ai_service.generate_description(
                product_name=listing.title,
                category=listing.category,
                condition=listing.status
            )
            if r.success:
                item_results["description"] = json.loads(r.output).get("description", "")
        
        if "tags" in skills:
            r = await ai_service.generate_tags(
                product_name=listing.title,
                category=listing.category
            )
            if r.success:
                item_results["tags"] = json.loads(r.output).get("tags", [])
        
        results[lid] = item_results
    
    return {"results": results}


# HTMX Fragment
@router.get("/fragment/skills")
async def skills_fragment(request: Request):
    """HTMX fragment for AI skills panel."""
    return templates.TemplateResponse(
        "partials/ai_skills.html",
        {"request": request, "skills": list_skills()}
    )


class CustomSkillRequest(BaseModel):
    id: str
    name: str
    description: str = ""
    system_prompt: str
    max_tokens: int = 150
    temperature: float = 0.7
    params: List[str] = []


@router.get("/skills/custom")
def get_custom_skills():
    """Get all custom micro skills from DB."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM micro_skills WHERE is_custom=1 ORDER BY created_at DESC")
        skills = []
        for row in cursor.fetchall():
            skill = dict(row)
            try:
                skill['params'] = json.loads(skill['params'])
            except:
                skill['params'] = []
            skills.append(skill)
        return skills


@router.post("/skills/custom")
def save_custom_skill(skill: CustomSkillRequest):
    """Save or update custom skill."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO micro_skills (id, name, description, system_prompt, max_tokens, temperature, params, is_custom, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1, CURRENT_TIMESTAMP)
            ON CONFLICT(id) DO UPDATE SET
                name=excluded.name,
                description=excluded.description,
                system_prompt=excluded.system_prompt,
                max_tokens=excluded.max_tokens,
                temperature=excluded.temperature,
                params=excluded.params,
                updated_at=CURRENT_TIMESTAMP
        """, (
            skill.id, skill.name, skill.description, skill.system_prompt, 
            skill.max_tokens, skill.temperature, json.dumps(skill.params)
        ))
        conn.commit()
    return {"success": True, "message": "Skill saved successfully"}


@router.delete("/skills/custom/{skill_id}")
def delete_custom_skill(skill_id: str):
    """Delete a custom skill."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM micro_skills WHERE id=?", (skill_id,))
        conn.commit()
    return {"success": True, "message": "Skill deleted"}


@router.post("/skills/test")
async def test_custom_skill(skill: CustomSkillRequest, context: str = Body(...)):
    """Test a custom skill dynamically."""
    from app.services.ai_service import ai_service
    result = await ai_service.call_llm(
        system_prompt=skill.system_prompt,
        user_prompt=context,
        temperature=skill.temperature,
        max_tokens=skill.max_tokens
    )
    if not result.success:
        raise HTTPException(status_code=500, detail=result.error)
    return {"success": True, "output": result.output, "tokens_used": result.tokens_used}


def list_skills():
    """List available AI skills including custom ones from DB."""
    default_skills = [
        {
            "id": "generate_title",
            "name": "Generate Title",
            "description": "Buat judul marketplace yang catchy & SEO-friendly",
            "params": ["product_name", "category", "brand", "condition", "keywords"],
            "is_custom": False
        },
        {
            "id": "generate_description",
            "name": "Generate Description",
            "description": "Tulis deskripsi produk lengkap & persuasif",
            "params": ["product_name", "category", "brand", "specs", "condition", "features", "includes", "tone"],
            "is_custom": False
        },
        {
            "id": "suggest_price",
            "name": "Suggest Price",
            "description": "Saran harga kompetitif berdasarkan pasar",
            "params": ["product_name", "category", "brand", "condition", "original_price", "specs", "age_months"],
            "is_custom": False
        },
        {
            "id": "suggest_category",
            "name": "Suggest Category",
            "description": "Rekomendasi kategori FB Marketplace",
            "params": ["product_name", "description", "brand"],
            "is_custom": False
        },
        {
            "id": "generate_tags",
            "name": "Generate Tags",
            "description": "Generate search tags untuk SEO",
            "params": ["product_name", "category", "description"],
            "is_custom": False
        },
        {
            "id": "optimize_listing",
            "name": "Optimize Listing",
            "description": "Analisis & optimasi listing existing",
            "params": ["title", "description", "price", "category"],
            "is_custom": False
        },
    ]

    # Fetch custom skills from DB
    try:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM micro_skills WHERE is_custom=1")
            for row in cursor.fetchall():
                skill = dict(row)
                try:
                    params = json.loads(skill['params'])
                except:
                    params = []
                default_skills.append({
                    "id": skill["id"],
                    "name": skill["name"],
                    "description": skill["description"],
                    "params": params,
                    "is_custom": True,
                    "system_prompt": skill["system_prompt"],
                    "max_tokens": skill["max_tokens"],
                    "temperature": skill["temperature"],
                })
    except Exception as e:
        print(f"Error fetching custom skills: {e}")

    return default_skills


# AI Usage Stats
@router.get("/stats")
def get_ai_stats():
    """Get AI usage statistics."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT skill, COUNT(*) as count, 
                   SUM(tokens_used) as total_tokens,
                   SUM(cost_usd) as total_cost
            FROM ai_usage
            GROUP BY skill
        """)
        return [dict(row) for row in cursor.fetchall()]


# Log AI usage
def log_ai_usage(skill: str, tokens: int, cost: float, success: bool, error: str = ""):
    """Log AI usage to database."""
    try:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS ai_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    skill TEXT NOT NULL,
                    tokens_used INTEGER DEFAULT 0,
                    cost_usd REAL DEFAULT 0,
                    success BOOLEAN DEFAULT 1,
                    error TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cursor.execute("""
                INSERT INTO ai_usage (skill, tokens_used, cost_usd, success, error)
                VALUES (?, ?, ?, ?, ?)
            """, (skill, tokens, cost, success, error))
            conn.commit()
    except Exception as e:
        print(f"Log AI usage error: {e}")
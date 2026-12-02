import os
import uuid
import base64
import hmac
from io import BytesIO
from typing import List, Dict, Any, Optional
from fastapi import APIRouter, HTTPException, File, UploadFile, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy import select
from services.database import get_async_session
from pydantic import BaseModel
from utils.asset_directory_utils import absolute_fastapi_asset_url, get_app_data_directory_env
from utils.document_path_security import validated_upload_extension
from utils.upload_limits import get_single_upload_limit_bytes, stream_upload_to_file

try:
    from fontTools.ttLib import TTFont
    from fontTools.ttLib.tables._n_a_m_e import table__n_a_m_e
    FONTTOOLS_AVAILABLE = True
except ImportError:
    FONTTOOLS_AVAILABLE = False

FONTS_ROUTER = APIRouter(prefix="/fonts", tags=["fonts"])

# Supported font file extensions
SUPPORTED_FONT_EXTENSIONS = {
    '.ttf': 'font/ttf',
    '.otf': 'font/otf', 
    '.woff': 'font/woff',
    '.woff2': 'font/woff2',
    '.eot': 'application/vnd.ms-fontobject'
}

class FontUploadResponse(BaseModel):
    success: bool
    font_name: str
    font_url: str
    message: Optional[str] = None

class FontListResponse(BaseModel):
    success: bool
    fonts: List[dict]
    message: Optional[str] = None


class UploadedFontsResponse(BaseModel):
    fonts: List[dict]


@FONTS_ROUTER.get("/template/{template_id}/versions/{revision}")
async def get_template_fonts(
    template_id: uuid.UUID,
    revision: int,
    digest: str = Query(pattern=r"^sha256:[a-f0-9]{64}$"),
    session=Depends(get_async_session),
):
    """Deliver verified existing faces only after owner and immutable pin checks."""
    from models.sql.svg_template import SvgTemplateVersion
    from services.svg_templates.catalog import get_template, scoped
    from services.svg_templates.storage import load_material
    from services.svg_templates.frame_fonts import resolve_font_manifest

    template = await get_template(session, template_id)
    version = await session.scalar(select(SvgTemplateVersion).where(
        SvgTemplateVersion.template_id == template.id,
        SvgTemplateVersion.revision == revision, *scoped(SvgTemplateVersion)))
    if version is None or not hmac.compare_digest(version.digest, digest):
        raise HTTPException(409, "svg_template_pin_stale")
    if not FONTTOOLS_AVAILABLE:
        raise HTTPException(503, "Font validation unavailable")
    try:
        # The artifact service verifies owner, object path, size and digest;
        # never accept a client-supplied asset URL or filesystem path.
        material = await load_material(session, version)
        entries = resolve_font_manifest(material["package"]["font_manifest"])
        faces = []
        seen = {}
        formats = {b"\x00\x01\x00\x00": ("ttf", "truetype"), b"true": ("ttf", "truetype"),
                   b"OTTO": ("otf", "opentype"), b"wOFF": ("woff", "woff"), b"wOF2": ("woff2", "woff2")}
        for asset, content in entries:
            with TTFont(BytesIO(content), fontNumber=asset.collection_index) as font:
                weight = int(font["OS/2"].usWeightClass)
                # resolve_font_manifest rejects variable/italic/oblique faces.
                style = "normal"
                if content[:4] == b"ttcf":
                    # Browser faces must contain the selected collection member,
                    # while the response digest remains the verified source identity.
                    standalone = BytesIO()
                    font.save(standalone)
                    content = standalone.getvalue()
            mime, browser_format = formats[content[:4]]
            keys = {(name.casefold(), weight, style) for name in (asset.family, *asset.family_aliases)}
            for key in keys:
                if key in seen and seen[key] != asset.digest:
                    raise ValueError("svg_template_font_face_conflict")
            if all(key in seen for key in keys):
                continue
            seen.update({key: asset.digest for key in keys})
            faces.append({"family": asset.family, "family_aliases": list(asset.family_aliases),
                          "weight": weight, "style": style, "format": browser_format,
                          "digest": asset.digest,
                          "data_url": f"data:font/{mime};base64,{base64.b64encode(content).decode('ascii')}"})
    except (ValueError, KeyError) as error:
        raise HTTPException(409, "svg_template_fonts_unavailable") from error
    return JSONResponse({"fonts": faces}, headers={"Cache-Control": "private, no-store",
                        "X-Content-Type-Options": "nosniff"})


def get_fonts_directory() -> str:
    """Get the fonts directory path, create if it doesn't exist"""
    app_data_dir = get_app_data_directory_env() or "/tmp/presenton"
    fonts_dir = os.path.join(app_data_dir, "fonts")
    os.makedirs(fonts_dir, exist_ok=True)
    return fonts_dir


def is_valid_font_file(file: UploadFile) -> bool:
    """Validate font file by extension and MIME type"""
    if not file.filename:
        return False
    
    file_ext = os.path.splitext(file.filename)[1].lower()
    if file_ext not in SUPPORTED_FONT_EXTENSIONS:
        return False
    
    # Check MIME type
    content_type = file.content_type or ""
    valid_mime_types = [
        "font/ttf", "font/otf", "font/woff", "font/woff2",
        "application/font-ttf", "application/font-otf", 
        "application/font-woff", "application/font-woff2",
        "application/x-font-ttf", "application/x-font-otf",
        "font/truetype", "font/opentype"
    ]
    
    return content_type in valid_mime_types


def _validated_font_filename(filename: str) -> tuple[str, str]:
    """Return a single safe display stem and a registered extension."""

    extension = validated_upload_extension(
        filename,
        tuple(SUPPORTED_FONT_EXTENSIONS),
    )
    stem = os.path.splitext(filename)[0].strip()
    if not stem:
        raise HTTPException(status_code=400, detail="Invalid font filename")
    return stem, extension


def _font_destination(fonts_dir: str, filename: str) -> str:
    root = os.path.realpath(fonts_dir)
    destination = os.path.realpath(os.path.join(root, filename))
    try:
        if os.path.commonpath([root, destination]) != root:
            raise HTTPException(status_code=400, detail="Invalid font filename")
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid font filename") from None
    return destination


def validate_and_extract_font_name(file_path: str) -> str:
    """Require a successful parser pass before a shared font is published."""

    if not FONTTOOLS_AVAILABLE:
        raise HTTPException(status_code=503, detail="Font validation unavailable")
    try:
        with TTFont(file_path, lazy=False) as font:
            name_table = font.get("name")
            if name_table is None:
                raise ValueError("missing name table")
            for name_id in (1, 4, 6):
                candidates = [
                    record
                    for record in name_table.names
                    if record.nameID == name_id
                ]
                candidates.sort(key=lambda record: record.langID not in {0, 0x409})
                for record in candidates:
                    name = record.toUnicode().strip()
                    if name:
                        return name
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(status_code=422, detail="Invalid font file") from error
    raise HTTPException(status_code=422, detail="Invalid font file")


def extract_font_name_from_file(file_path: str) -> str:
    """Extract the actual font family name from font file metadata"""
    if not FONTTOOLS_AVAILABLE:
        # Fallback to filename parsing if fonttools not available
        filename = os.path.basename(file_path)
        base_name = os.path.splitext(filename)[0]
        if '_' in filename and len(filename.split('_')[-1].split('.')[0]) == 8:
            # Remove UUID part
            parts = filename.split('_')
            if len(parts) > 1:
                return '_'.join(parts[:-1])
        return base_name
    
    try:
        font = TTFont(file_path)
        
        # Try to get font family name from name table
        if 'name' in font:
            name_table = font['name']
            
            # Preferred order: Family name (ID 1), then Full name (ID 4), then PostScript name (ID 6)
            for name_id in [1, 4, 6]:
                for record in name_table.names:
                    if record.nameID == name_id:
                        # Prefer English names
                        if record.langID == 0x409 or record.langID == 0:  # English
                            font_name = record.toUnicode().strip()
                            if font_name:
                                font.close()
                                return font_name
            
            # If no English name found, use any available family name
            for record in name_table.names:
                if record.nameID == 1:  # Family name
                    font_name = record.toUnicode().strip()
                    if font_name:
                        font.close()
                        return font_name
        
        font.close()
    except Exception as e:
        # If font parsing fails, fallback to filename
        print(f"Error reading font metadata from {file_path}: {e}")
    
    # Fallback to filename parsing
    filename = os.path.basename(file_path)
    base_name = os.path.splitext(filename)[0]
    if '_' in filename and len(filename.split('_')[-1].split('.')[0]) == 8:
        # Remove UUID part
        parts = filename.split('_')
        if len(parts) > 1:
            return '_'.join(parts[:-1])
    return base_name


@FONTS_ROUTER.post("/upload", response_model=FontUploadResponse)
async def upload_font(
    font_file: UploadFile = File(..., description="Font file to upload (.ttf, .otf, .woff, .woff2, .eot)")
):
    """
    Upload a font file and save it to the fonts directory.
    
    Args:
        font_file: Uploaded font file
    
    Returns:
        FontUploadResponse with font details and accessible URL
    
    Raises:
        HTTPException: If file validation fails or upload error occurs
    """
    try:
        # Validate file
        if not font_file.filename:
            raise HTTPException(
                status_code=400,
                detail="No file name provided"
            )
        
        if not is_valid_font_file(font_file):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid font file. Supported formats: {', '.join(SUPPORTED_FONT_EXTENSIONS.keys())}"
            )
        
        # Generate unique filename to avoid conflicts
        base_name, file_ext = _validated_font_filename(font_file.filename)
        unique_filename = f"{base_name}_{str(uuid.uuid4())[:8]}{file_ext}"
        
        # Get fonts directory
        fonts_dir = get_fonts_directory()
        font_path = _font_destination(fonts_dir, unique_filename)
        
        # Stream to disk so the configured upload limit is enforced even when
        # the client does not provide a Content-Length header. The shared helper
        # removes this destination if the stream exceeds the limit.
        await stream_upload_to_file(
            font_file,
            font_path,
            limit_bytes=get_single_upload_limit_bytes(),
            label="Font file",
        )
        try:
            font_name = validate_and_extract_font_name(font_path)
        except HTTPException:
            try:
                os.remove(font_path)
            except FileNotFoundError:
                pass
            raise
        
        # Generate accessible URL
        font_url = absolute_fastapi_asset_url(f"/app_data/fonts/{unique_filename}")
        
        return FontUploadResponse(
            success=True,
            font_name=font_name,
            font_url=font_url,
            message=f"Font '{font_name}' uploaded successfully"
        )
        
    except HTTPException:
        # Re-raise HTTP exceptions as-is
        raise
    except Exception as e:
        print(f"Error uploading font: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Error uploading font: {str(e)}"
        )


@FONTS_ROUTER.get("/list", response_model=FontListResponse)
async def list_fonts():
    """
    List all uploaded fonts with their accessible URLs.
    
    Returns:
        FontListResponse with list of available fonts
    """
    try:
        fonts_dir = get_fonts_directory()
        fonts = []
        
        # Get all font files in the directory
        if os.path.exists(fonts_dir):
            for filename in os.listdir(fonts_dir):
                file_path = os.path.join(fonts_dir, filename)
                
                if os.path.isfile(file_path):
                    file_ext = os.path.splitext(filename)[1].lower()
                    
                    if file_ext in SUPPORTED_FONT_EXTENSIONS:
                        # Get the real font name from file metadata
                        font_name = extract_font_name_from_file(file_path)
                        
                        # Extract original name (remove UUID suffix for display)
                        base_name = filename
                        if '_' in filename and len(filename.split('_')[-1].split('.')[0]) == 8:
                            # Remove UUID part for original_name display
                            parts = filename.split('_')
                            if len(parts) > 1:
                                base_name = '_'.join(parts[:-1]) + file_ext
                        
                        fonts.append({
                            "filename": filename,
                            "font_name": font_name,  # Real font family name from metadata
                            "original_name": base_name,
                            "font_url": absolute_fastapi_asset_url(f"/app_data/fonts/{filename}"),
                            "font_type": SUPPORTED_FONT_EXTENSIONS.get(file_ext, 'unknown'),
                            "file_size": os.path.getsize(file_path)
                        })
        
        return FontListResponse(
            success=True,
            fonts=fonts,
            message=f"Found {len(fonts)} font files"
        )
        
    except Exception as e:
        print(f"Error listing fonts: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Error listing fonts: {str(e)}"
        )


def extract_font_family_aliases(file_path: str) -> list[str]:
    """Return declared family names, including typographic/localized aliases."""
    if not FONTTOOLS_AVAILABLE:
        return []
    try:
        with TTFont(file_path, lazy=True) as font:
            name_table = font.get("name")
            if name_table is None:
                return []
            aliases = []
            # OpenType family, typographic family and WWS family names.
            # Full/PostScript names and filename heuristics are not aliases.
            for name_id in (16, 1, 21):
                for record in name_table.names:
                    if record.nameID != name_id:
                        continue
                    try:
                        name = record.toUnicode().strip()
                    except Exception:
                        continue
                    if name and name not in aliases:
                        aliases.append(name)
            return aliases
    except Exception:
        return []


@FONTS_ROUTER.get("/uploaded", response_model=UploadedFontsResponse)
async def get_uploaded_fonts():
    """
    Compatibility endpoint used by frontend theme flow.
    Returns id/name/url plus family aliases declared in each font's name table.
    """
    try:
        fonts_dir = get_fonts_directory()
        fonts = []

        if os.path.exists(fonts_dir):
            for filename in os.listdir(fonts_dir):
                file_path = os.path.join(fonts_dir, filename)
                if not os.path.isfile(file_path):
                    continue

                file_ext = os.path.splitext(filename)[1].lower()
                if file_ext not in SUPPORTED_FONT_EXTENSIONS:
                    continue

                font_name = extract_font_name_from_file(file_path)
                fonts.append(
                    {
                        "id": filename,
                        "name": font_name,
                        "family_aliases": extract_font_family_aliases(file_path),
                        "url": absolute_fastapi_asset_url(f"/app_data/fonts/{filename}"),
                    }
                )

        return UploadedFontsResponse(fonts=fonts)

    except Exception as e:
        print(f"Error getting uploaded fonts: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Error getting uploaded fonts: {str(e)}"
        )


@FONTS_ROUTER.delete("/delete/{filename}")
async def delete_font(filename: str):
    """
    Delete a font file from the fonts directory.
    
    Args:
        filename: Name of the font file to delete
    
    Returns:
        Success message
    """
    try:
        fonts_dir = get_fonts_directory()
        _validated_font_filename(filename)
        font_path = _font_destination(fonts_dir, filename)
        
        if not os.path.exists(font_path):
            raise HTTPException(
                status_code=404,
                detail=f"Font file '{filename}' not found"
            )
        
        # Validate it's actually a font file before deleting
        file_ext = os.path.splitext(filename.lower())[1]
        if file_ext not in SUPPORTED_FONT_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail="File is not a recognized font format"
            )
        
        os.remove(font_path)
        
        return {
            "success": True,
            "message": f"Font '{filename}' deleted successfully"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error deleting font: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Error deleting font: {str(e)}"
        )

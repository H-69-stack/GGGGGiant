import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Runtime data directory (must be defined before DB paths)
DATA_DIR = os.path.join(BASE_DIR, 'data')
UPLOADS_DIR = os.path.join(DATA_DIR, 'uploads')
CACHE_DIR = os.path.join(DATA_DIR, 'cache')
EXPORTS_DIR = os.path.join(DATA_DIR, 'exports')

# Database paths
DATABASE_DIR = os.path.join(BASE_DIR, 'database')
USER_DB = os.path.join(DATA_DIR, 'user.db')  # Runtime user DB in data directory
NORMAL_MOLD_DIR = os.path.join(DATABASE_DIR, 'normal-mold')
TAPER_MOLD_DIR = os.path.join(DATABASE_DIR, 'taper-mold')
TP_MOLD_DIR = os.path.join(DATABASE_DIR, 'tp-mold')

# Static files
STATIC_DIR = os.path.join(BASE_DIR, 'static')
DXF_TEMPLATES_DIR = os.path.join(STATIC_DIR, 'dxf_templates')
IMAGES_DIR = os.path.join(STATIC_DIR, 'images')

# License
LICENSE_JSON_PATH = os.path.join(STATIC_DIR, 'license.json')

# Process Planning (PP)
PP_DB_DIR = os.path.join(DATABASE_DIR, 'pp')
PP_TUBE_DB = os.path.join(PP_DB_DIR, 'tube_analysis.db')
# 工艺设计数据库：保存优化后的工艺参数设计，供下游模块（普通抽/TP抽/Taper/硬模成型）使用。
PP_DESIGN_DB = os.path.join(PP_DB_DIR, 'pp_design.db')
PP_UPLOADS_DIR = os.path.join(UPLOADS_DIR, 'pp')
PP_MESH_CACHE_DIR = os.path.join(CACHE_DIR, 'pp', 'mesh')
# Permanent storage for source files referenced by saved DB records.
PP_TUBE_SAVED_DIR = os.path.join(DATA_DIR, 'pp_saved_sources')

# Output root for generated files
OUTPUT_ROOT = os.path.join(DATA_DIR, 'exports')

# Ensure runtime directories exist
for d in [UPLOADS_DIR, CACHE_DIR, EXPORTS_DIR, PP_DB_DIR, PP_UPLOADS_DIR, PP_MESH_CACHE_DIR, PP_TUBE_SAVED_DIR]:
    os.makedirs(d, exist_ok=True)


class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY', 'giant-tube-app-secret-2026')
    MAX_CONTENT_LENGTH = 100 * 1024 * 1024  # 100MB max upload
    JSON_AS_ASCII = False

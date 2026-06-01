"""Auth API - Login, register, user management."""
import re
import secrets
from functools import wraps
from flask import Blueprint, request, jsonify
from core.common.db import UserDB
from core.common.license import license_check

auth_bp = Blueprint('auth', __name__)
user_db = UserDB()
_auth_sessions = {}

VALID_AUTHORITIES = {'user', 'admin'}
VALID_WORKROLES = {'ALL', '工艺规划', '模具设计', '硬膜成型'}


def validate_password(password):
    """Validate password meets requirements."""
    if len(password) < 8:
        return False, "密码长度不能少于8位"
    if not re.search(r'[A-Z]', password):
        return False, "密码必须包含大写字母"
    if not re.search(r'[a-z]', password):
        return False, "密码必须包含小写字母"
    if not re.search(r'[0-9]', password):
        return False, "密码必须包含数字"
    if not re.search(r'[^a-zA-Z0-9]', password):
        return False, "密码必须包含特殊字符"
    return True, "验证通过"


def _public_user(user):
    public = dict(user)
    public.pop('password', None)
    return public


def _current_user():
    token = request.headers.get('X-Auth-Token', '')
    if not token:
        auth_header = request.headers.get('Authorization', '')
        if auth_header.startswith('Bearer '):
            token = auth_header[7:]
    session = _auth_sessions.get(token)
    if not session:
        return None
    success, user = user_db.get_user(session['id'])
    if not success:
        _auth_sessions.pop(token, None)
        return None
    request.auth_token = token
    return user


def require_login(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        user = _current_user()
        if not user:
            return jsonify({'success': False, 'message': '请先登录'}), 401
        request.current_user = user
        return f(*args, **kwargs)
    return wrapper


def require_admin(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        user = _current_user()
        if not user:
            return jsonify({'success': False, 'message': '请先登录'}), 401
        if user.get('authority') != 'admin':
            return jsonify({'success': False, 'message': '只有管理员可以进行用户管理'}), 403
        request.current_user = user
        return f(*args, **kwargs)
    return wrapper


def _validate_user_payload(data, *, allow_authority=False):
    try:
        user_id = int(data.get('id'))
        if user_id <= 0:
            return False, '账号必须为正整数'
    except (TypeError, ValueError):
        return False, '账号必须为数字'

    authority = data.get('authority', 'user')
    if not allow_authority:
        authority = 'user'
    if authority not in VALID_AUTHORITIES:
        return False, '权限类型不合法'

    workrole = data.get('workrole')
    if workrole not in VALID_WORKROLES:
        return False, '用户类型不合法'

    data['id'] = user_id
    data['authority'] = authority
    return True, '验证通过'


@auth_bp.route('/login', methods=['POST'])
def login():
    """User login."""
    data = request.get_json()
    user_id = data.get('id', '')
    password = data.get('password', '')

    if not user_id or not password:
        return jsonify({'success': False, 'message': '账号或密码不能为空'}), 400

    # Query user
    success, result = user_db.query_user(user_id, password)
    if success:
        # Check license
        lic_valid, lic_info = license_check(result['license'])
        token = secrets.token_urlsafe(32)
        _auth_sessions[token] = {'id': result['id']}
        return jsonify({
            'success': True,
            'user': _public_user(result),
            'token': token,
            'license_valid': lic_valid,
            'license_info': lic_info if lic_valid else None,
            'license_message': lic_info if not lic_valid else None
        })
    else:
        return jsonify({'success': False, 'message': result}), 401


@auth_bp.route('/register', methods=['POST'])
@require_admin
def register():
    """Admin-only user registration."""
    data = request.get_json()
    required = ['id', 'name', 'password', 'license', 'workrole']
    for field in required:
        if not data.get(field):
            return jsonify({'success': False, 'message': f'{field}不能为空'}), 400

    valid, msg = _validate_user_payload(data, allow_authority=True)
    if not valid:
        return jsonify({'success': False, 'message': msg}), 400

    # Validate password
    valid, msg = validate_password(data['password'])
    if not valid:
        return jsonify({'success': False, 'message': msg}), 400

    # Validate license
    lic_valid, lic_msg = license_check(data['license'])
    if not lic_valid:
        return jsonify({'success': False, 'message': lic_msg}), 400

    success, message = user_db.register_user(data)
    if success:
        return jsonify({'success': True, 'message': message})
    else:
        return jsonify({'success': False, 'message': message}), 400


@auth_bp.route('/users', methods=['GET'])
@require_admin
def get_all_users():
    """Get all users (admin only)."""
    success, result = user_db.query_all_users()
    if success:
        return jsonify({'success': True, 'users': [_public_user(user) for user in result]})
    else:
        return jsonify({'success': True, 'users': [], 'message': result})


@auth_bp.route('/users/<int:user_id>', methods=['DELETE'])
@require_admin
def delete_user(user_id):
    """Delete a user."""
    if request.current_user['id'] == user_id:
        return jsonify({'success': False, 'message': '不能删除当前登录用户'}), 400
    success, message = user_db.delete_user(user_id)
    return jsonify({'success': success, 'message': message})


@auth_bp.route('/users/<int:user_id>', methods=['PUT'])
@require_login
def update_user(user_id):
    """Update user information."""
    data = request.get_json()
    current_user = request.current_user
    is_admin = current_user.get('authority') == 'admin'

    if not is_admin and current_user['id'] != user_id:
        return jsonify({'success': False, 'message': '只能修改自己的账号信息'}), 403

    if is_admin:
        allowed_fields = {'name', 'password', 'license', 'authority', 'workrole'}
    else:
        allowed_fields = {'password', 'license'}

    update_data = {'id': user_id}
    for key in allowed_fields:
        if key in data and data[key] not in (None, ''):
            update_data[key] = data[key]

    if not is_admin and 'password' in update_data:
        if data.get('old_password') != current_user.get('password'):
            return jsonify({'success': False, 'message': '旧密码错误'}), 400

    if 'password' in update_data:
        valid, msg = validate_password(update_data['password'])
        if not valid:
            return jsonify({'success': False, 'message': msg}), 400

    if 'license' in update_data:
        lic_valid, lic_msg = license_check(update_data['license'])
        if not lic_valid:
            return jsonify({'success': False, 'message': lic_msg}), 400

    if 'authority' in update_data and update_data['authority'] not in VALID_AUTHORITIES:
        return jsonify({'success': False, 'message': '权限类型不合法'}), 400

    if 'workrole' in update_data and update_data['workrole'] not in VALID_WORKROLES:
        return jsonify({'success': False, 'message': '用户类型不合法'}), 400

    success, message = user_db.update_user(update_data)
    return jsonify({'success': success, 'message': message})


@auth_bp.route('/me', methods=['GET'])
@require_login
def get_me():
    """Get current user info (for account page)."""
    current_user = request.current_user
    user_id = request.args.get('id') or current_user['id']
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        return jsonify({'success': False, 'message': '用户ID不合法'}), 400

    if user_id != current_user['id'] and current_user.get('authority') != 'admin':
        return jsonify({'success': False, 'message': '只能查看自己的账号信息'}), 403

    success, result = user_db.get_user(user_id)
    if success:
        from core.common.license import license_check
        lic_valid, lic_info = license_check(result['license'])
        return jsonify({
            'success': True,
            'user': _public_user(result),
            'license_valid': lic_valid,
            'license_info': lic_info if lic_valid else '许可无效'
        })
    else:
        return jsonify({'success': False, 'message': result}), 404


@auth_bp.route('/signup', methods=['POST'])
def public_signup():
    """Public signup endpoint (no admin check)."""
    data = request.get_json()
    required = ['id', 'name', 'password', 'license', 'workrole']
    for field in required:
        if not data.get(field):
            return jsonify({'success': False, 'message': f'{field}不能为空'}), 400

    valid, msg = _validate_user_payload(data, allow_authority=False)
    if not valid:
        return jsonify({'success': False, 'message': msg}), 400

    # Validate password
    valid, msg = validate_password(data['password'])
    if not valid:
        return jsonify({'success': False, 'message': msg}), 400

    # Validate license
    lic_valid, lic_msg = license_check(data['license'])
    if not lic_valid:
        return jsonify({'success': False, 'message': lic_msg}), 400

    # Public signup can only create normal users, even if the request body says otherwise.
    data['authority'] = 'user'
    success, message = user_db.register_user(data)
    if success:
        return jsonify({'success': True, 'message': message})
    else:
        return jsonify({'success': False, 'message': message}), 400

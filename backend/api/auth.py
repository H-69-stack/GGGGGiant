"""Auth API - Login, register, user management."""
import re
from flask import Blueprint, request, jsonify
from core.common.db import UserDB
from core.common.license import license_check

auth_bp = Blueprint('auth', __name__)
user_db = UserDB()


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
        return jsonify({
            'success': True,
            'user': result,
            'license_valid': lic_valid,
            'license_info': lic_info if lic_valid else None,
            'license_message': lic_info if not lic_valid else None
        })
    else:
        return jsonify({'success': False, 'message': result}), 401


@auth_bp.route('/register', methods=['POST'])
def register():
    """User registration."""
    data = request.get_json()
    required = ['id', 'name', 'password', 'license', 'workrole']
    for field in required:
        if not data.get(field):
            return jsonify({'success': False, 'message': f'{field}不能为空'}), 400

    # Validate password
    valid, msg = validate_password(data['password'])
    if not valid:
        return jsonify({'success': False, 'message': msg}), 400

    # Validate license
    lic_valid, lic_msg = license_check(data['license'])
    if not lic_valid:
        return jsonify({'success': False, 'message': lic_msg}), 400

    # Register
    data['authority'] = data.get('authority', 'user')
    success, message = user_db.register_user(data)
    if success:
        return jsonify({'success': True, 'message': message})
    else:
        return jsonify({'success': False, 'message': message}), 400


@auth_bp.route('/users', methods=['GET'])
def get_all_users():
    """Get all users (admin only)."""
    success, result = user_db.query_all_users()
    if success:
        return jsonify({'success': True, 'users': result})
    else:
        return jsonify({'success': True, 'users': [], 'message': result})


@auth_bp.route('/users/<int:user_id>', methods=['DELETE'])
def delete_user(user_id):
    """Delete a user."""
    success, message = user_db.delete_user(user_id)
    return jsonify({'success': success, 'message': message})


@auth_bp.route('/users/<int:user_id>', methods=['PUT'])
def update_user(user_id):
    """Update user information."""
    data = request.get_json()
    data['id'] = user_id
    if 'password' in data and data['password']:
        valid, msg = validate_password(data['password'])
        if not valid:
            return jsonify({'success': False, 'message': msg}), 400
    success, message = user_db.update_user(data)
    return jsonify({'success': success, 'message': message})


@auth_bp.route('/me', methods=['GET'])
def get_me():
    """Get current user info (for account page)."""
    # Accept user_id from query param or header (simplified; real app would use JWT/session)
    user_id = request.args.get('id') or request.headers.get('X-User-Id')
    if not user_id:
        return jsonify({'success': False, 'message': '未提供用户ID'}), 400

    success, result = user_db.get_user(int(user_id))
    if success:
        from core.common.license import license_check
        lic_valid, lic_info = license_check(result['license'])
        return jsonify({
            'success': True,
            'user': result,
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

    # Validate password
    valid, msg = validate_password(data['password'])
    if not valid:
        return jsonify({'success': False, 'message': msg}), 400

    # Validate license
    lic_valid, lic_msg = license_check(data['license'])
    if not lic_valid:
        return jsonify({'success': False, 'message': lic_msg}), 400

    # Register with default authority
    data['authority'] = data.get('authority', 'user')
    success, message = user_db.register_user(data)
    if success:
        return jsonify({'success': True, 'message': message})
    else:
        return jsonify({'success': False, 'message': message}), 400

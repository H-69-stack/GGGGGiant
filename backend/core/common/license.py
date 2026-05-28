import json
import time
import os

from config import LICENSE_JSON_PATH


def read_license_json():
    """Read the license JSON file."""
    if not os.path.exists(LICENSE_JSON_PATH):
        return {}
    with open(LICENSE_JSON_PATH, 'r') as f:
        return json.load(f)


def license_check(license_key):
    """
    Check if a license is valid.
    Returns (is_valid, info_or_message).
    """
    license_dict = read_license_json()
    if license_key not in license_dict:
        return False, '许可证不存在'

    entry = license_dict[license_key]
    time_now = time.time()
    start_time = entry['start']
    end_time = entry['end']
    end_timestamp = time.mktime(time.strptime(end_time, '%Y-%m-%d'))

    if time_now <= end_timestamp:
        return True, {'start': start_time, 'end': end_time}
    else:
        return False, f'最后可用日期 {end_time}，许可证已过期，请联系管理员。'

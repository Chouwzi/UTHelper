"""Shared desktop notification content; native adapters own delivery only."""
from datetime import datetime
from core.time_utils import format_remaining_time
from core.display_utils import get_type_display, get_urgency_display, urgency_str, clean_course_name


def _get(obj, key, default=''):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def _parse_iso(value):
    try:
        return datetime.fromisoformat(str(value)) if value else None
    except (TypeError, ValueError):
        return None


def format_desktop_notification(assignments):
    """Gửi thông báo desktop sử dụng windows-toasts."""
    if not assignments:
        return '', '', None

    # Thông báo đổi điểm: hiển thị điểm cũ -> mới thay vì định dạng deadline.
    if all(getattr(a, "is_grade_alert", False) for a in assignments):
        if len(assignments) == 1:
            title = str(_get(assignments[0], "title", "📊 Điểm mới"))
            msg = str(_get(assignments[0], "body", ""))
        else:
            title = f"📊 UTHelper · {len(assignments)} thay đổi điểm"
            lines = [
                f"{_get(a, 'item_name', '')} ({_get(a, 'old_grade', '-')} → {_get(a, 'new_grade', '-')})"
                for a in assignments[:3]
            ]
            if len(assignments) > 3:
                lines.append(f"+{len(assignments) - 3} thay đổi khác")
            msg = "\n".join(lines)
        return title, msg, None

    # Build concise, scannable notification text
    if len(assignments) == 1:
        a = assignments[0]
        title_raw = _get(a, 'title', 'Bài tập mới')
        course_raw = _get(a, 'course_name', '') or _get(a, 'course', '')
        course = clean_course_name(course_raw) if course_raw else course_raw

        # Type & urgency display
        task_type = _get(a, 'type', '') or _get(a, 'event_type', '')
        type_emoji, type_label = get_type_display(task_type)
        urg_emoji, urg_label = get_urgency_display(_get(a, 'urgency', 'safe'))
        remaining = format_remaining_time(_get(a, 'deadline', None))

        title = f"{urg_emoji} {title_raw}"
        msg = f"📚 {course} · {type_emoji} {type_label}\n⏰ {remaining}"
    else:
        # Count by urgency
        critical = sum(1 for a in assignments if urgency_str(_get(a, 'urgency', 'safe')) == 'critical')
        warning = sum(1 for a in assignments if urgency_str(_get(a, 'urgency', 'safe')) == 'warning')
        other = len(assignments) - critical - warning

        title = f"📋 UTHelper · {len(assignments)} hoạt động"

        parts = []
        if critical:
            parts.append(f"🔴 {critical} khẩn cấp")
        if warning:
            parts.append(f"🟠 {warning} sắp hạn")
        if other:
            parts.append(f"🟢 {other} khác")
        msg = " · ".join(parts)

    launch_url = None
    if len(assignments) == 1:
        launch_url = str(_get(assignments[0], "url", "") or "")
    return title, msg, launch_url



def format_class_schedule_notification(value):
    subject = str(value.get("subject") or "Buổi học sắp bắt đầu").strip()
    start_at = _parse_iso(value.get("class_start_at"))
    start_label = start_at.strftime("%H:%M") if start_at else "sắp tới"
    delivery_mode = str(value.get("delivery_mode") or "").strip().casefold()
    mode_label = "Trực tuyến" if delivery_mode == "online" else "Trực tiếp"
    try:
        lead_hours = int(value.get("lead_hours", 1))
    except (TypeError, ValueError):
        lead_hours = 1
    details = [mode_label, f"Còn {lead_hours} giờ nữa", f"Bắt đầu lúc {start_label}"]
    room = str(value.get("room") or "").strip()
    campus = str(value.get("campus") or "").strip()
    if room:
        details.append(f"Phòng {room}")
    if campus:
        details.append(campus)
    note = str(value.get("note") or "").strip()
    if note:
        details.append(note)
    title = f"📚 Sắp đến giờ học: {subject}"
    body = " · ".join(details)

    return title, body

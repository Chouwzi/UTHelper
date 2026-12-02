from __future__ import annotations

import math
from typing import Any, Literal
from core.academic_radar.config import RADAR_CONFIG, RadarConfig
from core.academic_radar.color_scale import score_to_color, score_to_status
from core.academic_radar.gpa_planner import PASS_POINT, course_point4
from core.academic_radar.models import (
    ConfidenceLevel,
    CourseGradeItem,
    RadarMetric,
    RadarProfile,
    SemesterGradeData,
)

METRIC_KEYS_ORDER = [
    "total_power",   # 12h: Tổng Lực
    "foundation",    # 2h:  Nền Tảng
    "breakthrough",  # 4h:  Bứt Phá
    "rhythm",        # 6h:  Giữ Nhịp
    "finish",        # 8h:  Về Đích
    "resilience",    # 10h: Trụ Vững
]

METRIC_LABELS = {
    "total_power": "Tổng Lực",
    "foundation": "Nền Tảng",
    "breakthrough": "Bứt Phá",
    "rhythm": "Giữ Nhịp",
    "finish": "Về Đích",
    "resilience": "Trụ Vững",
}

METRIC_DESCRIPTIONS = {
    "total_power": "Đánh giá tổng quát toàn bộ kết quả học tập trong học kỳ theo trọng số tín chỉ.",
    "foundation": "Mức độ đồng đều và kết quả bạn xây dựng trong suốt quá trình học tập.",
    "breakthrough": "Mức điểm của nhóm 1/3 tín chỉ có kết quả xuất sắc nhất trong học kỳ.",
    "rhythm": "Mức độ duy trì phong độ từ điểm quá trình sang điểm thi kết thúc học phần.",
    "finish": "Mặt bằng kết quả ở các bài thi và đánh giá giai đoạn kết thúc học phần.",
    "resilience": "Mức điểm của nhóm 1/3 tín chỉ có kết quả thấp nhất trong học kỳ.",
}

METRIC_CALCULATION_TEXTS = {
    "total_power": "Lấy trực tiếp từ điểm trung bình học lực học kỳ (GPA hệ 10 quy đổi sang thang điểm 100).",
    "foundation": "Tính bằng trung bình có trọng số theo tín chỉ của tất cả điểm quá trình (thường kỳ).",
    "breakthrough": "Tính từ 1/3 số tín chỉ có điểm tổng kết cao nhất trong kỳ, tính trung bình theo trọng số tín chỉ.",
    "rhythm": "Tính dựa trên mức giảm từ điểm quá trình sang điểm thi. Điểm thi cao hơn quá trình không bị tính là giảm phong độ.",
    "finish": "Tính bằng trung bình có trọng số theo tín chỉ của tất cả điểm thi kết thúc học phần.",
    "resilience": "Tính từ 1/3 số tín chỉ có điểm tổng kết thấp nhất trong kỳ, tính trung bình theo trọng số tín chỉ.",
}


def _is_eligible_academic(course: CourseGradeItem) -> bool:
    return (
        course.credits > 0
        and not course.is_transferred
        and course.eligibility.status in ("academic", "unknown")
    )


def weighted_mean(grades_and_credits: list[tuple[float, float]]) -> float | None:
    """Calculates credit-weighted mean. Returns None if total credits is 0."""
    valid = [(g, c) for g, c in grades_and_credits if g is not None and math.isfinite(g) and math.isfinite(c) and c > 0]
    if not valid:
        return None
    total_credits = sum(c for _, c in valid)
    if total_credits <= 0:
        return None
    return sum(g * c for g, c in valid) / total_credits


def weighted_tail_mean(
    courses: list[CourseGradeItem],
    direction: Literal["highest", "lowest"] = "highest",
    fraction: float = 1.0 / 3.0,
) -> tuple[float | None, list[dict[str, Any]]]:
    """Calculates weighted mean of a fractional tail (e.g. top 1/3 or bottom 1/3 credits).

    Handles boundary courses with precise fractional credits to avoid abrupt jumps.
    Returns (mean_score, contributing_courses).
    """
    eligible = [
        c for c in courses
        if c.final_grade is not None and math.isfinite(c.final_grade) and _is_eligible_academic(c)
    ]
    if not eligible:
        return None, []

    total_credits = sum(c.credits for c in eligible)
    target_credits = total_credits * fraction
    if target_credits <= 0:
        return None, []

    # Sort descending for highest, ascending for lowest
    sorted_courses = sorted(
        eligible,
        key=lambda x: (x.final_grade or 0.0),
        reverse=(direction == "highest"),
    )

    accumulated_credits = 0.0
    weighted_sum = 0.0
    contributors: list[dict[str, Any]] = []

    for c in sorted_courses:
        remaining = target_credits - accumulated_credits
        if remaining <= 0.0001:
            break
        credits_to_take = min(c.credits, remaining)
        weighted_sum += (c.final_grade or 0.0) * credits_to_take
        accumulated_credits += credits_to_take
        contributors.append({
            "course_name": c.course_name,
            "course_code": c.course_code,
            "grade": c.final_grade,
            "credits_used": credits_to_take,
            "total_credits": c.credits,
        })

    if accumulated_credits <= 0:
        return None, []

    return weighted_sum / accumulated_credits, contributors


def _resolve_confidence(coverage: float, config: RadarConfig) -> ConfidenceLevel:
    if coverage >= config.complete_coverage:
        return "complete"
    if coverage >= config.minimum_coverage:
        return "partial"
    return "insufficient"


def calculate_total_power(
    summary: dict[str, Any] | None, courses: list[CourseGradeItem]
) -> tuple[float | None, float]:
    """Calculates Total Power (0..100) from summary GPA 10. Returns (score, coverage)."""
    summary = summary or {}
    gpa_val = _optional_float(summary.get("diemTBHocLuc"))
    if gpa_val is not None:
        score = gpa_val * 10.0
        return max(0.0, min(100.0, score)), 1.0

    # Fallback to credit-weighted final grades if summary GPA is absent
    academic_courses = [c for c in courses if _is_eligible_academic(c)]
    if not academic_courses:
        return None, 0.0

    pairs = [(c.final_grade, c.credits) for c in academic_courses if c.final_grade is not None]
    mean = weighted_mean(pairs)
    if mean is None:
        return None, 0.0

    total_credits = sum(c.credits for c in academic_courses)
    covered_credits = sum(c for _, c in pairs)
    coverage = covered_credits / total_credits if total_credits > 0 else 0.0
    return max(0.0, min(100.0, mean * 10.0)), coverage


def calculate_foundation(courses: list[CourseGradeItem]) -> tuple[float | None, float, list[dict[str, Any]]]:
    """Calculates Foundation score (WeightedMean of process grades). Returns (score, coverage, contributors)."""
    academic_courses = [
        c for c in courses
        if c.eligibility.status in ("academic", "unknown") and c.credits > 0 and not c.is_transferred
    ]
    if not academic_courses:
        return None, 0.0, []

    pairs = [(c.process_grade, c.credits) for c in academic_courses if c.process_grade is not None]
    mean = weighted_mean(pairs)
    total_credits = sum(c.credits for c in academic_courses)
    covered_credits = sum(c for _, c in pairs)
    coverage = covered_credits / total_credits if total_credits > 0 else 0.0

    if mean is None:
        return None, 0.0, []

    contributors = [
        {"course_name": c.course_name, "grade": c.process_grade, "credits": c.credits}
        for c in academic_courses if c.process_grade is not None
    ]
    return max(0.0, min(100.0, mean * 10.0)), coverage, contributors


def calculate_finish(courses: list[CourseGradeItem]) -> tuple[float | None, float, list[dict[str, Any]]]:
    """Calculates Finish score (WeightedMean of exam grades). Returns (score, coverage, contributors)."""
    academic_courses = [
        c for c in courses
        if c.eligibility.status in ("academic", "unknown") and c.credits > 0 and not c.is_transferred
    ]
    if not academic_courses:
        return None, 0.0, []

    pairs = [(c.exam_grade, c.credits) for c in academic_courses if c.exam_grade is not None]
    mean = weighted_mean(pairs)
    total_credits = sum(c.credits for c in academic_courses)
    covered_credits = sum(c for _, c in pairs)
    coverage = covered_credits / total_credits if total_credits > 0 else 0.0

    if mean is None:
        return None, 0.0, []

    contributors = [
        {"course_name": c.course_name, "grade": c.exam_grade, "credits": c.credits}
        for c in academic_courses if c.exam_grade is not None
    ]
    return max(0.0, min(100.0, mean * 10.0)), coverage, contributors


def calculate_breakthrough(
    courses: list[CourseGradeItem], config: RadarConfig
) -> tuple[float | None, float, list[dict[str, Any]]]:
    """Calculates Breakthrough score (Upper 1/3 tail mean * 10). Returns (score, coverage, contributors)."""
    academic_courses = [
        c for c in courses
        if c.eligibility.status in ("academic", "unknown") and c.credits > 0 and not c.is_transferred
    ]
    if not academic_courses:
        return None, 0.0, []

    total_credits = sum(c.credits for c in academic_courses)
    covered_credits = sum(c.credits for c in academic_courses if c.final_grade is not None)
    coverage = covered_credits / total_credits if total_credits > 0 else 0.0

    tail_mean, contributors = weighted_tail_mean(
        academic_courses, direction="highest", fraction=config.tail_fraction
    )
    if tail_mean is None:
        return None, 0.0, []

    return max(0.0, min(100.0, tail_mean * 10.0)), coverage, contributors


def calculate_rhythm(
    courses: list[CourseGradeItem], config: RadarConfig
) -> tuple[float | None, float, list[dict[str, Any]]]:
    """Calculates Rhythm score based on drop from process to exam grade. Returns (score, coverage, contributors)."""
    academic_courses = [
        c for c in courses
        if c.eligibility.status in ("academic", "unknown") and c.credits > 0 and not c.is_transferred
    ]
    if not academic_courses:
        return None, 0.0, []

    courses_with_both = [
        c for c in academic_courses
        if c.process_grade is not None and c.exam_grade is not None
    ]
    total_credits = sum(c.credits for c in academic_courses)
    covered_credits = sum(c.credits for c in courses_with_both)
    coverage = covered_credits / total_credits if total_credits > 0 else 0.0

    if not courses_with_both:
        return None, 0.0, []

    drops = []
    contributors = []
    for c in courses_with_both:
        diff = (c.process_grade or 0.0) - (c.exam_grade or 0.0)
        drop = max(0.0, diff)
        drops.append((drop, c.credits))
        if drop > 0.0:
            contributors.append({
                "course_name": c.course_name,
                "process_grade": c.process_grade,
                "exam_grade": c.exam_grade,
                "drop": drop,
                "credits": c.credits,
            })

    contributors.sort(key=lambda x: x["drop"], reverse=True)
    avg_drop = weighted_mean(drops)
    if avg_drop is None:
        avg_drop = 0.0

    raw_score = 100.0 - (avg_drop * config.rhythm_penalty)
    clamped_score = max(0.0, min(100.0, raw_score))
    return clamped_score, coverage, contributors


def calculate_resilience(
    courses: list[CourseGradeItem], config: RadarConfig
) -> tuple[float | None, float, list[dict[str, Any]]]:
    """Calculates Resilience score (Lower 1/3 tail mean * 10). Returns (score, coverage, contributors)."""
    academic_courses = [
        c for c in courses
        if c.eligibility.status in ("academic", "unknown") and c.credits > 0 and not c.is_transferred
    ]
    if not academic_courses:
        return None, 0.0, []

    total_credits = sum(c.credits for c in academic_courses)
    covered_credits = sum(c.credits for c in academic_courses if c.final_grade is not None)
    coverage = covered_credits / total_credits if total_credits > 0 else 0.0

    tail_mean, contributors = weighted_tail_mean(
        academic_courses, direction="lowest", fraction=config.tail_fraction
    )
    if tail_mean is None:
        return None, 0.0, []

    return max(0.0, min(100.0, tail_mean * 10.0)), coverage, contributors


def _build_deterministic_insight(metrics: dict[str, RadarMetric]) -> str:
    """Generates an honest, deterministic summary insight based on score relationships."""
    foundation = metrics.get("foundation")
    finish = metrics.get("finish")
    breakthrough = metrics.get("breakthrough")
    resilience = metrics.get("resilience")

    f_score = foundation.score if foundation and foundation.score is not None else None
    e_score = finish.score if finish and finish.score is not None else None
    b_score = breakthrough.score if breakthrough and breakthrough.score is not None else None
    r_score = resilience.score if resilience and resilience.score is not None else None

    # Rule 1: Accelerating at the finish
    if f_score is not None and e_score is not None and (e_score - f_score) >= 5.0:
        return "Điểm thi cuối kỳ tăng trưởng tích cực so với điểm quá trình trên nhiều học phần."

    # Rule 2: Dropping at the finish
    if f_score is not None and e_score is not None and (f_score - e_score) >= 5.0:
        return "Điểm cuối kỳ đang thấp hơn mặt bằng quá trình ở một vài học phần."

    # Rule 3: High dispersion between top and bottom
    if b_score is not None and r_score is not None and (b_score - r_score) >= 15.0:
        return "Kết quả học tập có sự phân hóa giữa nhóm học phần thế mạnh và nhóm cần củng cố."

    # Rule 4: Very solid baseline across all courses
    if r_score is not None and r_score >= 85.0:
        return "Mặt bằng điểm số của tất cả các học phần duy trì rất vững chắc và đồng đều."

    if b_score is not None and b_score >= 85.0:
        return "Bạn có những học phần thế mạnh bứt phá nổi bật trong học kỳ."

    return "Hồ sơ học tập phản ánh phong độ ổn định qua các giai đoạn học phần."


def _round_half_up(val: float | None) -> int | None:
    if val is None:
        return None
    return int(math.floor(val + 0.5))


def _optional_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped or stripped == "-":
            return None
        value = stripped.replace(",", ".")
    try:
        numeric = float(value)
    except (ValueError, TypeError):
        return None
    if not math.isfinite(numeric):
        return None
    return numeric


def calculate_radar_profile(
    semester: SemesterGradeData,
    previous_semester: SemesterGradeData | None = None,
    config: RadarConfig = RADAR_CONFIG,
) -> RadarProfile:
    """Computes the full 6-axis Academic Radar profile for a given semester."""
    summary = semester.summary or {}
    courses = semester.courses

    # 1. Total Power
    tp_score, tp_cov = calculate_total_power(summary, courses)
    tp_raw = (tp_score / 10.0) if tp_score is not None else None

    # 2. Foundation
    f_score, f_cov, f_contrib = calculate_foundation(courses)
    f_raw = (f_score / 10.0) if f_score is not None else None

    # 3. Breakthrough
    b_score, b_cov, b_contrib = calculate_breakthrough(courses, config)
    b_raw = (b_score / 10.0) if b_score is not None else None

    # 4. Rhythm
    r_score, r_cov, r_contrib = calculate_rhythm(courses, config)
    r_raw = r_score

    # 5. Finish
    fin_score, fin_cov, fin_contrib = calculate_finish(courses)
    fin_raw = (fin_score / 10.0) if fin_score is not None else None

    # 6. Resilience
    res_score, res_cov, res_contrib = calculate_resilience(courses, config)
    res_raw = (res_score / 10.0) if res_score is not None else None

    raw_scores = {
        "total_power": (tp_score, tp_raw, "/10", tp_cov, [], []),
        "foundation": (f_score, f_raw, "/10", f_cov, f_contrib, []),
        "breakthrough": (b_score, b_raw, "/10", b_cov, b_contrib, []),
        "rhythm": (r_score, r_raw, "/100", r_cov, [], r_contrib),
        "finish": (fin_score, fin_raw, "/10", fin_cov, fin_contrib, []),
        "resilience": (res_score, res_raw, "/10", res_cov, [], res_contrib),
    }

    # If previous semester is provided, calculate its profile for delta
    prev_metrics: dict[str, RadarMetric] = {}
    if previous_semester is not None:
        prev_profile = calculate_radar_profile(previous_semester, None, config)
        prev_metrics = prev_profile.metrics

    metrics: dict[str, RadarMetric] = {}
    ordered_metrics: list[RadarMetric] = []

    for key in METRIC_KEYS_ORDER:
        score, raw_val, raw_unit, cov, pos_c, neg_c = raw_scores[key]
        conf = _resolve_confidence(cov, config)
        color = score_to_color(score)
        status = score_to_status(score)
        display_score = _round_half_up(score)

        delta = None
        if key in prev_metrics and prev_metrics[key].score is not None and score is not None:
            delta = round(score - prev_metrics[key].score, 1)

        metric = RadarMetric(
            key=key,
            label=METRIC_LABELS[key],
            score=score,
            display_score=display_score,
            raw_value=raw_val,
            raw_unit=raw_unit,
            coverage=cov,
            confidence=conf,
            status=status,
            color=color,
            description=METRIC_DESCRIPTIONS[key],
            calculation_text=METRIC_CALCULATION_TEXTS[key],
            positive_courses=pos_c,
            negative_courses=neg_c,
            delta_vs_previous=delta,
        )
        metrics[key] = metric
        ordered_metrics.append(metric)

    # Determine strongest and weakest metrics
    valid_metrics = [m for m in ordered_metrics if m.score is not None and m.confidence != "insufficient"]
    strongest: list[RadarMetric] = []
    weakest: list[RadarMetric] = []

    if valid_metrics:
        max_score = max(m.score for m in valid_metrics) # type: ignore
        strongest = [m for m in valid_metrics if m.score is not None and abs(m.score - max_score) <= 1.0][:2]

        min_score = min(m.score for m in valid_metrics) # type: ignore
        weakest = [m for m in valid_metrics if m.score is not None and abs(m.score - min_score) <= 1.0][:2]

    # Overall coverage
    cov_values = [m.coverage for m in ordered_metrics]
    overall_coverage = sum(cov_values) / len(cov_values) if cov_values else 0.0

    valid_count = len(valid_metrics)
    is_polygon_viable = valid_count >= config.minimum_metrics_for_polygon

    # Summary GPA fields (Portal summary authoritative when present; fall back per-field from graded academic courses)
    gpa_10 = _optional_float(summary.get("diemTBHocLuc"))
    gpa_4 = _optional_float(summary.get("diemTBTinChi"))
    credits_earned = _optional_float(summary.get("stcdatHocKy"))
    if credits_earned is None:
        credits_earned = _optional_float(summary.get("soTCDat"))

    eligible_graded = [
        c
        for c in courses
        if _is_eligible_academic(c)
        and c.final_grade is not None
        and math.isfinite(c.final_grade)
    ]
    if eligible_graded:
        if gpa_10 is None:
            gpa_10 = weighted_mean(
                [(float(c.final_grade), c.credits) for c in eligible_graded]
            )
        if gpa_4 is None:
            gpa_4 = weighted_mean(
                [
                    (pt4, c.credits)
                    for c in eligible_graded
                    if (pt4 := course_point4(c)) is not None
                ]
            )
        if credits_earned is None:
            credits_earned = float(
                sum(
                    c.credits
                    for c in eligible_graded
                    if c.is_passed
                    and (pt4 := course_point4(c)) is not None
                    and pt4 >= PASS_POINT
                )
            )

    # Tín chỉ đăng ký = tín chỉ đạt + không đạt; thiếu dữ liệu thì cộng từ các học phần trong kỳ.
    credits_failed = _optional_float(summary.get("soTCKhongDat"))
    course_credits = sum(c.credits for c in courses if c.credits > 0 and not c.is_transferred)
    if credits_earned is not None:
        credits_registered = max(
            float(credits_earned) + float(credits_failed or 0.0), float(course_credits)
        )
    else:
        credits_registered = float(course_credits) if course_credits > 0 else None
    cumulative_gpa_10 = _optional_float(summary.get("diemTBHocLucTichLuy"))
    cumulative_gpa_4 = _optional_float(summary.get("diemTBTinChiTichLuy"))
    credits_cumulative = _optional_float(summary.get("soTCTichLuy"))
    classification = summary.get("xepLoaiHocLuc") or summary.get("xepLoai")
    training_point = _optional_float(summary.get("soDiemRenLuyen"))
    if training_point is None:
        training_point = _optional_float(summary.get("diemRenLuyen"))

    has_course_grade_data = any(
        any(
            value is not None
            for value in (
                course.process_grade,
                course.exam_grade,
                course.final_grade,
                course.credit_grade,
            )
        )
        or bool((course.letter_grade or "").strip())
        or any(component.score is not None for component in course.components)
        for course in courses
    )
    insight = (
        _build_deterministic_insight(metrics)
        if has_course_grade_data
        else "Học kỳ này chưa có điểm học phần để đánh giá."
    )

    return RadarProfile(
        semester_id=semester.id,
        semester_name=semester.name,
        metrics=metrics,
        ordered_metrics=ordered_metrics,
        strongest_metrics=strongest,
        weakest_metrics=weakest,
        overall_coverage=overall_coverage,
        is_polygon_viable=is_polygon_viable,
        gpa_10=gpa_10,
        gpa_4=gpa_4,
        credits_earned=credits_earned,
        credits_registered=credits_registered,
        cumulative_gpa_10=cumulative_gpa_10,
        cumulative_gpa_4=cumulative_gpa_4,
        credits_cumulative=credits_cumulative,
        classification=str(classification) if classification else None,
        training_point=training_point,
        insight_text=insight,
        scoring_version=config.scoring_version,
    )

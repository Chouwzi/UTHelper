# Đặc tả Thiết kế Kiến trúc: Dual-Site Non-WS Turbo Web Engine + Mobile Stage A (Option B)

- **Ngày lập**: 2026-12-03
- **Trạng thái**: Chờ phê duyệt đặc tả thiết kế (**Option B** — *Full Dual-Site Non-WS Turbo Architecture + Mobile Stage A*, đã qua Builder Check)
- **Phạm vi**: Toàn bộ luồng xác thực, đồng bộ Dashboard/Calendar/Courses/Grades, xem/tải tệp, **Nộp bài tập native (`Nộp bài`)**, **Làm bài & Xem lại Quiz (`Làm bài` / `Xem lại`)**, đồng bộ trạng thái liên tab, `DemoSandbox`, Desktop (Windows/macOS/Linux) và Mobile Stage A (Android/iOS) trên **CẢ HAI** hệ thống `https://courses.ut.edu.vn` và `https://thnn.ut.edu.vn`.
- **Tài liệu nền tảng bắt buộc tuân thủ**: [AGENTS.md](../../../.agents/AGENTS.md), [test_architecture_boundaries.py](../../../tests/test_architecture_boundaries.py), [ADR 0001](../../adr/0001-refactoring-boundaries.md), [ADR 0002](../../adr/0002-activity-notification-pipeline.md), [ADR 0005](../../adr/0005-local-office-previews.md), [ADR 0006](../../adr/0006-rust-core-tauri-native-migration.md).

---

## 1. Mục đích & Lý do (Intent & Why)

### 1.1 Nguyên nhân gốc đã xác minh thực nghiệm
Trường Đại học Giao thông Vận tải TP.HCM (UTH) đã tắt Moodle Web Services (`$CFG->enablewebservices = 0`) trên **`https://courses.ut.edu.vn`** (**Moodle 4.3** `MOODLE_403_STABLE`, giao diện `edly`, ngôn ngữ mặc định `lang="vi"` nhưng nhiều môn đặt `forcelang="en"`, `M.cfg.sessiontimeout = 3600`), đồng nhất trạng thái với **`https://thnn.ut.edu.vn`** (**Moodle 4.5** `MOODLE_405_STABLE`, giao diện `edly`, ngôn ngữ mặc định `lang="en"`, `sessiontimeout = 3600`):

1. **Toàn bộ 4 đầu cuối `/webservice/*` và `/login/token.php` đều tê liệt trên cả 2 site**:
   - `POST /login/token.php` (`service=moodle_mobile_app`) trả về `{"errorcode":"enablewsdescription"}`.
   - `POST /webservice/rest/server.php` trả về **HTTP 403** kèm thân trang HTML bảo trì `01h00–04h00` nguyên bản (do nginx `error_page 403` của UTH dùng chung mẫu bảo trì) và chèn script Cloudflare thụ động `cdn-cgi/challenge-platform/scripts/jsd/main.js`.
   - `POST /webservice/upload.php` và `GET /webservice/pluginfile.php?token=...` trả về `accessexception` / không thể cấp token vì `webservice/pluginfile.php:55` yêu cầu `$webservicelib->authenticate_user($token)`.
2. **Toàn bộ mặt phẳng Web/AJAX phiên cookie hoạt động 100% trên cả 2 site**:
   - Đã kiểm chứng trực tiếp mã nguồn PHP `MOODLE_403_STABLE` & `MOODLE_405_STABLE` (`lib/external/classes/external_api.php::call_external_function`): endpoint `/lib/ajax/service.php` chỉ kiểm tra `$info->allowed_from_ajax` (`ajax => true`), `isloggedin()` và `require_sesskey()`, **hoàn toàn không kiểm tra `$CFG->enablewebservices`**.
   - Các đầu cuối `/login/index.php`, `/lib/ajax/service.php` (392 hàm trên 4.3 / 420 hàm trên 4.5; 36 hàm đã kiểm thử live `OK` trên cả 2 site), `/lib/ajax/service-nologin.php`, `/repository/repository_ajax.php`, `/repository/draftfiles_ajax.php`, `/pluginfile.php`, và toàn bộ trang `/mod/*`, `/course/*`, `/grade/report/*` đều trả HTTP 200 ổn định.
   - Đã chứng minh thực nghiệm `ajax => false` (hoặc chặn quyền sinh viên) đối với **100%** hàm `mod_assign_*`, `mod_quiz_*`, `core_files_*`, `gradereport_*`, `core_course_get_contents`, `core_enrol_get_users_courses`, `core_webservice_get_site_info`.

### 1.2 Ma trận ảnh hưởng hiện tại & Các lỗi phụ đã xác định

| Phân hệ | `courses.ut.edu.vn` (4.3) | `thnn.ut.edu.vn` (4.5) | Cơ chế hỏng gốc (`file:line`) |
|---|---|---|---|
| **Đăng nhập & Xác thực** | **Hỏng** | **Hỏng** (bị chặn dây chuyền) | `login_dialog.py:136` & `settings_view.py:1776,2127` gọi `client.login()` (chỉ gọi `_get_ws_token()` tại `client.py:2529-2587`). `enablewsdescription` bị ánh xạ sai thành `"Sai mã số sinh viên hoặc mật khẩu"` (`login_dialog.py:190-196`) và không đóng dấu `UTH_CREDENTIALS_ORIGIN` (`client.py:2564`), kéo theo `can_authenticate_html_session()` trả `False`. |
| **Tổng quan (`Dashboard`) & Lịch (`Calendar`)** | **Hỏng** | **Hỏng** (chết lây + Lỗi phụ #1) | `DataOrchestrator._fetch_via_ws_api()` (`data_orchestrator.py:753-759`) thoát sớm khi WS `_get_userid()` là `None`, không chạm tới nhánh THNN (`:828`). Dù chạm tới, `_download_thnn_calendar` (`:493`) và cào HTML tháng (`:633`) đều thiếu `User-Agent` nên bị Cloudflare chặn 403 (`:633` còn rò rỉ response). |
| **Môn học (`Courses`) & Xem/Tải tệp** | **Hỏng** | **Suy giảm** | `CoursesWsProvider` (`providers.py:308-576`) phụ thuộc 100% WS + `/webservice/pluginfile.php`. `ThnnCourseProvider` (`providers.py:578-918`) bỏ rơi `summary`/`progress`/manual completion, hỏng khi file `> 2 MiB` (`providers.py:753-808` tải thẳng file nhị phân qua `open_session_url`), hỏng trên 4.5 `mod_subsection`, không khớp `HKIII`/mã THNN với Portal (`shortname_parser.py:16,23`, `catalog_service.py:138-152`). Ảnh mô tả `gui/core/utils.py:651,714` viết lại sang `/webservice/pluginfile.php?token=...` nên hỏng cả 2 site. |
| **Bảng điểm (`Bảng điểm` / `Điểm môn`)** | Portal chạy; Moodle **hỏng** | **Sai dữ liệu** | `GradeMonitor` (`grade_monitor.py:143`) và `CourseGradeMonitor` (`course_grades_service.py:70`) gọi WS. Trên HTML `table.user-grade`, `providers.py:837,850` kiểm `baggt`/`level1` trên `<tr>` thay vì `<th>`, thiếu `baggb`, dính chữ `"Grade analysis"` của Moodle 4.5 (`providers.py:844`, `course_grade_scraper.py:82`), dính nhãn loại chữ hoa (`"Quiz ..."`) và thêm hàng header/category giả (`course_grade_scraper.py:69-103`). |
| **Nộp bài tập (`Nộp bài`)** | **Hỏng** | **Bị chặn cứng** | `SubmissionWorkflow` (`submission_workflow.py`) gọi 8 đầu cuối WS + tải lại toàn bộ file cũ về RAM rồi đẩy lên lại. THNN bị chặn cứng tại `detail_view.py:1383-1391`, `app_controller.py:2260,3693`, và `client.py:3184`. |
| **Làm bài & Xem lại Quiz** | Làm bài chạy được nếu vào được; **Xem lại hỏng** | Làm bài chạy được; **Xem lại hỏng** | `QuizPlayerView` không dùng WS nhưng `_guarded_open_quiz_activity` (`app_controller.py:3662-3679`) luôn rơi về `site_kind="courses"` vì tham số đầu là `QuizLaunchTarget`. Xem lại trên `courses` phụ thuộc WS (chưa kể nút xem lại live là `<form method="post">`, không có thẻ `<a>`!); trên `thnn` Moodle 4.5 đã **xóa `table.quizattemptsummary`** thay bằng `div.card` (`mod_quiz/list_of_attempts`), làm `activity_service.py:1748` luôn trả 0 lượt thi! |
| **Thông báo Desktop & Mobile** | **Hỏng** (+ Lỗi phụ #2) | **Hỏng** (bị xóa báo thức) | `background_sync.py:163-176` gọi `self.service.logout()` khi `MOODLE_WS_TOKEN == ""`, **xóa sạch Room DB + `AlarmManager` trên Android và `receiptsKey` + `UNCalendarNotificationTrigger` trên iOS**! Android `MoodleWsClient.kt:296` gặp 403 HTML ném `JSONException` dẫn tới vòng lặp `Result.retry()` vô hạn. `NotificationPolicy` (`notification_policy.py:96-105`, Kotlin, Swift) chặn toàn bộ cảnh báo `courses` nếu `submission_status == "unknown"`. Lỗi phụ #2: `src/notifiers/windows.py:596` ném `OverflowError` chết luồng scheduler khi hạn nộp xa hơn `threading.TIMEOUT_MAX` (~49.7 ngày). |
| **Phát hiện bảo trì (`maintenance.py`)** | **Lỗi kép** (âm tính giả + dương tính giả ẩn) | **Lỗi kép** | `maintenance.py:49` chặn mọi trang chứa chuỗi `"cdn-cgi/challenge-platform"`, vô tình làm mù cảnh báo bảo trì thật `01h00–04h00` vì Cloudflare gắn `jsd/main.js`. Nếu chỉ xóa dòng `:49` mà không xác minh root `/login/index.php`, mọi HTTP 403 cục bộ (như `/webservice/rest/server.php`) sẽ bị báo nhầm là bảo trì toàn site. |

### 1.3 Chỉ đạo cốt lõi của người dùng
Giải pháp không chỉ khôi phục tính năng mà phải đạt tiêu chuẩn cao hơn động cơ WS trước đây:
1. **Nhanh hơn WS cũ một cách đo được** (giảm handshake TLS, bật gzip cho AJAX, gộp batch RPC, lưu phiên mã hóa tránh đăng nhập lại, nộp bài tại chỗ không tải/đẩy lại file cũ).
2. **Mượt hơn (0ms đóng băng giao diện Flet)**, tiến trình tải lên theo luồng (`%` + `MB/s` + nút Hủy), đồng bộ trạng thái tức thì giữa 4 tab.
3. **Chính xác 100%** trên cả Moodle 4.3 `vi`/`en` (`courses`) lẫn Moodle 4.5 `en`/`vi` (`thnn`), kể cả các khóa đặt `forcelang` trộn ngôn ngữ trong cùng một phiên đồng bộ.
4. **Hỗ trợ native đầy đủ Nộp bài tập và Làm bài / Xem lại Quiz trên CẢ HAI site `Courses` và `THNN`**.

---

## 2. Mục tiêu, Phạm vi loại trừ & Anti-Goals

### 2.1 Mục tiêu (Goals)
- **Tốc độ vượt trội WS cũ (đã đo kiểm chứng thực tế trên mạng VN)**:
  - Vẽ giao diện từ cache (SWR): **`~15–40 ms`** (0 mạng).
  - Đồng bộ nền trạng thái ổn định (warm steady-state poll, 85–95% chu kỳ không đổi): **`~0.5–1.1s`** (so với `2.0–3.5s` WS cũ — nhanh hơn **2.5–5x**, giảm **~90% số request**, **0 TLS handshake**).
  - Khởi động ấm đầy đủ (`courses` + `thnn`): **`~1.1–1.7s`** (so với `3.0–5.0s` WS cũ — giảm **93% TLS handshake**, giảm **90–94% dung lượng JSON** nhờ `Accept-Encoding: gzip`).
  - Nộp bài thêm 2 MB vào bài đã có 25 MB / xóa 1 file / đổi tên: **`~0.6–4s`**, chỉ truyền phần sai khác (nhanh hơn **10–50x** WS cũ, giảm **96–99.96%** lưu lượng, RAM cố định `O(64 KB)`).
- **Đồng nhất hoàn toàn 2 site (`Courses` 4.3 & `THNN` 4.5)**: Mọi màn hình (`Tổng quan`, `Lịch`, `Môn học`, `Bảng điểm`, `Điểm môn`, `DetailView`, `PaneAssignmentView`, `QuizActivityView`, `QuizPlayerView`) vận hành cùng một kiến trúc non-WS trên cả 2 tên miền.
- **Độ tin cậy & An toàn tuyệt đối**: Vượt qua toàn bộ **13 bất biến an toàn Red-Team** (Mục 5.7), không mất bài nộp, không đá phiên thi, không rò rỉ bí mật.
- **Bảo toàn 100% `DemoSandbox` (`uthelper_demo`)**: Chạy offline hoàn toàn với 0 socket mạng cho quy trình duyệt CH Play / Microsoft Store.

### 2.2 Phạm vi loại trừ (Non-Goals)
- **Không** triển khai trình đồng bộ nền non-WS viết bằng Kotlin (`Stage B` trong `MoodleSyncWorker.kt`) trong đợt này — trì hoãn sang **ADR 0006 Phase 4** (`uthelper-core` Rust + `UniFFI`) để tránh nhân đôi bộ phân tích HTML 4.3/4.5 bằng Kotlin và tránh xung đột `AppSecretVault`/`QuizSessionLease` xuyên runtime.
- **Không** thay thế tầng HTTP stdlib `urllib` bằng thư viện bên thứ ba (`httpx`, `requests`, `curl_cffi`, `aiohttp`).
- **Không** xây dựng trình soạn thảo WYSIWYG nộp bài `onlinetext` mới hay vượt mặt khóa nộp bài nhóm (`team_submission=True` tiếp tục fail-closed và mở In-App WebView để tránh ghi đè bài đồng đội).
- **Không** cố chạy bài thi yêu cầu Safe Exam Browser (`quizaccess_seb`) trong WebView nhúng (chỉ phát hiện sớm và cảnh báo sinh viên).
- **Không** thay thế `PortalClient` (`portal-publicapp.ut.edu.vn`) cho Academic Radar (`Bảng điểm`) và Lịch học hôm nay.

### 2.3 Anti-Goals (Những thất bại KHÔNG ĐƯỢC PHÉP xảy ra dù tính năng "chạy được")
1. **Đá văng sinh viên đang làm bài kiểm tra / mở WebView**: Tuyệt đối không để luồng sync nền, nút "Kiểm tra đăng nhập", hay lệnh xóa bài nộp tạo phiên `POST /login/index.php` thứ 2 dưới `$CFG->limitconcurrentlogins = 1`.
2. **Kích hoạt nhầm đồng hồ bài tập giới hạn thời gian (Timed Assignment)**: Tuyệt đối không gọi `GET editsubmission` khi chỉ mở xem bài tập hoặc trước khi kiểm tra `has_timelimit_gate` (trên Moodle 4.3 `courses`, gọi `editsubmission` ghi vĩnh viễn `timestarted = time()` vào CSDL dù sinh viên không bấm lưu!).
3. **Mất dữ liệu bài nộp thầm lặng**: Không bao giờ gửi rỗng `onlinetext_editor[*]` trên bài tập kết hợp văn bản + tệp; không bỏ sót tệp thứ 6 trở lên bị Moodle ẩn trong `div.hidefull.full_assignsubmission_file_<sid>`; không coi phản hồi HTTP 200 (chứa form lỗi) là đã lưu thành công.
4. **Phá hỏng thông báo Mobile khi không có WS token**: Không được gọi `logout()` từ `background_sync.py` làm xóa Room DB / `AlarmManager` / `UNCalendarNotificationTrigger`.
5. **Treo vòng lặp sự kiện UI Flet**: Không chạy `BeautifulSoup`, `os.lstat`/`Path.resolve`, hoặc đọc/ghi JSON đĩa đồng bộ trên main event loop.
6. **Rò rỉ bí mật hoặc dữ liệu cá nhân (PII)**: Không ghi `MoodleSession` ra `settings.json` dạng văn bản thuần; không để lộ JWT 544 ký tự trong `ClassSession.link`, `sesskey`/`token` trong log lỗi; cấm gọi `core_course_get_enrolled_users_by_cmid` (trả 1,818 sinh viên cùng lớp).
7. **Sập Reviewer Demo Mode**: Không để cổng `can_authenticate_html_session()` (vốn trả `False` ở Demo Mode) ẩn dữ liệu mẫu hoặc khóa bài kiểm thử `tests/test_demo_*.py`.

---

## 3. Ràng buộc Kiến trúc & Môi trường (Constraints)

1. **Ràng buộc `.agents/AGENTS.md` & `tests/test_architecture_boundaries.py`**:
   - `test_core_does_not_import_gui` (`:79`): `src/core/` tuyệt đối không import `gui`.
   - `test_no_new_gui_component_to_app_controller_imports` (`:94`): Không thêm import `gui.app_controller` mới trong `gui.components`.
   - `test_no_new_gui_to_low_level_moodle_ws_imports` & `test_low_level_moodle_ws_is_hidden_behind_moodle_service` (`:116-150`): Chỉ `core.moodle_service` và `core.ws_functions` được import `core.ws_functions`. Mọi workflow mới không chạm `core.ws_functions`.
   - `test_models_config_dependency_is_explicit_debt_only` (`:152`): `src/models.py` giữ 0 import `config`.
   - `test_no_new_core_to_config_or_platform_utils_imports` (`:160-211`): **MỌI module mới trong `src/core/moodle/` (hoặc `src/core/*`) PHẢI là Pure DI — tuyệt đối 0 import `config`, 0 import `platform_utils`**. Mọi thao tác đọc/ghi cấu hình hay bí mật phải được truyền qua Protocol/callback từ Composition Root (`AppController` / `DataOrchestrator` / `MoodleClient`).
   - `test_core_does_not_import_analytics_or_diagnostics` (`:214`): `src/core/` không import `analytics` hoặc `diagnostics`.
2. **Tương thích 1:1 với ADR 0006 (`docs/adr/0006-rust-core-tauri-native-migration.md`)**:
   - Các Protocol trong `src/core/moodle/ports.py` (`MoodleTransportPort`, `SessionStorePort`, `WsCapabilityPort`, `SubmissionGatewayPort`, `ClockPort`) được thiết kế khớp 1:1 với các Rust traits (`HttpTransport`, `SecretStore`, `Clock`, `CancellationToken`) trong `crates/uthelper-core`, giúp Phase 2–4 chuyển dịch trực tiếp mà không phải đổi hợp đồng nghiệp vụ.
   - Không nhân đôi parser HTML 4.3/4.5 sang Kotlin trước Phase 4 `UniFFI`.
3. **Giới hạn Kho bí mật Windows `CredWriteW`**:
   - `win32cred.CredWrite` mã hóa mật khẩu sang UTF-16LE với giới hạn cứng `CRED_MAX_CREDENTIAL_BLOB_SIZE = 2560 bytes` (**1,280 ký tự UTF-16LE**, không phải 2,560 ký tự).
   - Bộ mã hóa `SessionStore` áp đặt trần cứng **`len(blob.encode("utf-16-le")) <= 2048` bytes** (1,024 ký tự); thực tế lưu đủ 2 site kèm `MOODLEID1_` tốn **~390 ký tự = 780 bytes** (~30.5% giới hạn).
4. **0 Dependency Runtime Bên Thứ Ba Mới**:
   - Chỉ sử dụng Python 3.14 stdlib (`urllib.request`, `http.client`, `ssl`, `selectors`, `json`, `html`, `threading`, `queue`, `os`, `io`) và các thư viện đã có sẵn trong `pyproject.toml` (`beautifulsoup4`, `flet`, `keyring`).
5. **Luồng Git & Kiểm chứng**:
   - Làm việc trên nhánh tính năng riêng (nhánh từ `develop`, không commit thẳng vào `main`/`develop`), cập nhật ADR mới cho thay đổi ranh giới giao thức non-WS và ghi nhật ký vào `docs/architecture/refactoring-log.md`.

---

## 4. Các Phương án Đã Cân nhắc & Lý do Chọn Option B

| Tiêu chí | Option A: Emergency Patch (WebView Submission) | **Option B: Full Dual-Site Non-WS Turbo + Mobile Stage A (ĐÃ CHỌN)** | Option C: Option B + Kotlin Session Worker ("Stage B") |
|---|---|---|---|
| **Tóm tắt kỹ thuật** | Chuyển sync sang AJAX/HTML `Connection: close` cơ bản; đẩy Nộp bài & Xem lại Quiz vào `CoursesWebViewPane`. | Gói Pure DI `src/core/moodle/`, `WsCapabilityGate`, stdlib `KeepAliveHTTPSHandler`, lưu phiên mã hóa `MoodleSession`+`MOODLEID1_`, AJAX batch + gzip + delta Tier-2, `WebSubmissionGateway` + streaming upload native trên **CẢ 2 site**, Dual 4.3/4.5 Quiz Overview/Review, `ActivityStateBus` + 0ms UI offload, `DemoSandbox` parity, Mobile **Stage A**. | Toàn bộ Option B + viết `MoodleSessionClient` bằng Kotlin trong `MoodleSyncWorker.kt` chạy login HTML + AJAX + cào HTML `assign/index.php` & `quiz/view.php` ở chế độ nền Android. |
| **Tốc độ so với WS cũ** | Chậm hơn WS cũ (không Keep-Alive, không batch triệt để, mở WebView chậm). | **Nhanh hơn WS cũ rõ rệt**: warm sync `0.5–1.1s` (**5–7x**), nộp bài append/delete/rename **10–50x**, `-93%` TLS, `-94%` dung lượng JSON. | Giống Option B trên foreground; thêm poll nền khi app Android bị kill. |
| **Nộp bài & Quiz Review** | Mất nộp bài native; dính bẫy Android `allowContentAccess: false` (`app_webview_settings.dart:268-269`) và trần 4 MiB loopback (`local_preview_server.py:111`); mất xác minh `SubmissionWorkflow`. | **100% Native trên CẢ `Courses` (4.3) và `THNN` (4.5)** với streaming `%`/`MB/s`/Hủy, xác minh 2 lớp và bảo toàn mọi bất biến an toàn. | Giống Option B. |
| **Rủi ro & Nợ kỹ thuật** | Bỏ sót lỗi 4.5 `list_of_attempts`, `mod_subsection`, `table.user-grade`, `HKIII` Portal join, lỗi treo UI. | Phạm vi 4 lát cắt rõ ràng, dễ kiểm thử từng phần; Android tạm dùng báo thức chính xác từ snapshot foreground (giống iOS) cho tới ADR 0006 Phase 4. | Rất cao: nhân đôi parser HTML 4.3/4.5 trộn ngôn ngữ bằng Kotlin ngay trước Phase 4 Rust `UniFFI`; thêm rủi ro xung đột `AppSecretVault` Python↔Kotlin và đá phiên `QuizSessionLease` khi worker nền tự login lại. |
| **Kết luận** | **Loại** — vi phạm yêu cầu cốt lõi của người dùng. | **KHUYẾN NGHỊ & ĐÃ PHÊ DUYỆT** | **Trì hoãn Stage B sang ADR 0006 Phase 4** (giữ nguyên Kotlin WS worker cũ để tự hoạt động lại nếu UTH mở lại WS). |

---

## 5. Kiến trúc Kỹ thuật Chi tiết (The Decided How)

### Tổng quan Kiến trúc Hệ thống

```mermaid
flowchart TD
    UI["Flet UI Layer: Dashboard / Calendar / Courses / DetailView / QuizPlayerView"]
    BUS["ActivityStateBus (state_sync_bus.py)"]
    CTRL["AppController & CoursesCoordinator (Composition Root)"]

    subgraph CoreMoodle["Pure DI Package: src/core/moodle/ (0 config / 0 platform_utils / 0 gui)"]
        PORTS["ports.py (1:1 ADR 0006 Traits)"]
        GATE["WsCapabilityGate (service-nologin.php)"]
        SESS["SessionStore (2-site Encrypted Envelope)"]
        KA["KeepAliveHTTPSHandler (Stdlib ALPN + 7-Point Gate)"]
        SYNC["WebSyncAdapter (Tier-1 Gzip Batch + Tier-2 Delta)"]
        CPROV["MoodleWebCourseProvider (get_state + 4.3/4.5 HTML)"]
        SUBGW["WebSubmissionGateway (editsubmission + draftfiles + Streaming)"]
        QPARSE["quiz_overview_parser.py (Dual 4.3 Table/Form + 4.5 Cards)"]
    end

    CLIENT["MoodleClient (SingleFlight + QuizSessionLease + InteractiveWebSessionLease)"]
    MSERV["MoodleService (Dual-Backend Facade: WS <-> Web)"]
    CFG["config.py (update_moodle_session + _credential_epoch)"]
    DEMO["DemoSandbox (4.3/4.5 Offline AJAX + HTML Router)"]
    MOB["Mobile Stage A (background_sync.py + AlarmManager / UNCalendar)"]

    UTH_C["courses.ut.edu.vn (Moodle 4.3 edly vi/en)"]
    UTH_T["thnn.ut.edu.vn (Moodle 4.5 edly en/vi)"]
    PORTAL["portal-publicapp.ut.edu.vn (Stateless JWT)"]

    UI <--> BUS
    UI --> CTRL
    CTRL --> MSERV
    CTRL --> SYNC
    CTRL --> CPROV
    CTRL --> SUBGW
    CTRL --> MOB
    CTRL -.->|"DI Callbacks"| CFG
    MSERV --> GATE
    SYNC --> CLIENT
    CPROV --> CLIENT
    SUBGW --> CLIENT
    SYNC --> QPARSE
    CPROV --> QPARSE
    CLIENT --> KA
    CLIENT --> SESS
    CLIENT --> GATE
    CLIENT -.->|"is_demo_mode()"| DEMO
    SESS -.->|"read_blob / update_moodle_session"| CFG
    KA --> UTH_C
    KA --> UTH_T
    CTRL --> PORTAL
```

---

### 5.1 Gói Pure DI `src/core/moodle/` & Ports, Transport, `maintenance.py` và `WsCapabilityGate`

#### A. Cấu trúc gói `src/core/moodle/` (0 import `config`, `platform_utils`, `gui`, `core.ws_functions`)
Tạo gói thuần DI `src/core/moodle/` gồm 8 module trách nhiệm đơn lẻ:

1. **`src/core/moodle/ports.py`**: Khai báo các `typing.Protocol` đối xứng 1:1 với ADR 0006 (`crates/uthelper-core`):
   - `MoodleTransportPort` (↔ Rust `HttpTransport`): `open_session_url`, `open_session_raw`, `call_ajax_api`, `call_ajax_batch`, `post_session_form_no_redirect`, `post_session_multipart`, `download_session_file`, `download_session_file_to_path`.
   - `SessionStorePort` (↔ Rust `SecretStore`): `load_site_session(origin, username) -> PersistedSiteSession | None`, `save_site_session(origin, username, session) -> bool`, `clear_site_session(origin, username) -> bool`, `clear_all(username) -> bool`.
   - `WsCapabilityPort`: `is_ws_available(origin) -> bool`, `record_ws_disabled(origin, reason, ttl_seconds)`, `record_ws_enabled(origin)`, `should_probe_half_open(origin) -> bool`.
   - `SubmissionGatewayPort`: `load_snapshot(cmid) -> SubmissionSnapshot`, `open_edit_context(cmid) -> EditSubmissionContext`, `list_draft_files(ctx, filepath) -> DraftAreaListing`, `upload_draft_file(ctx, file, ..., on_progress, cancel_event)`, `delete_draft_files(ctx, targets)`, `mkdir_draft(ctx, filepath, dirname)`, `update_draft_file(ctx, ...)`, `save_submission(ctx, ...) -> FormSubmitOutcome`, `load_confirm_context(cmid)`, `confirm_submit(confirm_ctx, accept_statement) -> FormSubmitOutcome`, `remove_submission(cmid) -> FormSubmitOutcome`.
   - `ClockPort` (↔ Rust `Clock`): `now_epoch() -> float`, `monotonic() -> float`.
2. **`src/core/moodle/capability_gate.py`**: `WsCapabilityGate` per-origin circuit breaker + lưu metadata phi bí mật (`ws_capabilities.json` truyền qua đường dẫn `Path` từ Composition Root).
3. **`src/core/moodle/keepalive_handler.py`**: `KeepAliveHTTPSHandler(urllib.request.HTTPSHandler)` + `_KeepAliveResponseWrapper` + `IDEMPOTENT_READ_AJAX_METHODS`.
4. **`src/core/moodle/session_store.py`**: Bộ mã hóa/giải mã phong bì phiên 2-site `MoodleSessionStore`, nhận callback `read_blob: Callable[[], str]` và `update_blob: Callable[[Callable[[str], str], str], bool]` từ Composition Root.
5. **`src/core/moodle/web_sync_adapter.py`**: `MoodleWebSyncAdapter` thực thi Tier-1 batched AJAX + Tier-2 course-level HTML hydration + delta `updates_since` cho cả `courses` và `thnn`.
6. **`src/core/moodle/web_course_provider.py`**: `MoodleWebCourseProvider(client, source)` (thay thế cả `CoursesWsProvider` khi WS tắt và nâng cấp `ThnnCourseProvider`) + `AdaptiveCoursesProvider(ws_provider, web_provider, ws_gate)`.
7. **`src/core/moodle/submission_web_gateway.py`**: `WebSubmissionGateway` + `_MultipartStreamReader` + `UploadCancelledError` cho nộp bài tập native trên cả 2 site.
8. **`src/core/moodle/quiz_overview_parser.py`**: Bộ phân tích dùng chung `parse_quiz_overview_html(html, base_url)` hỗ trợ song song Moodle 4.3 (`table.quizattemptsummary` + `<form action*="review.php">`) và Moodle 4.5 (`mod_quiz/list_of_attempts` cards).

- **`src/core/moodle_service.py`**: Giữ vai trò facade duy nhất được phép import `core.ws_functions` (đáp ứng `test_architecture_boundaries.py:134-150`); bổ sung chế độ dual-backend định tuyến sang Web/AJAX adapter khi `ws_gate.is_ws_available(origin)` trả `False`.

#### B. Hợp đồng lưu phiên mã hóa `config.update_moodle_session` & `_credential_epoch`
Tái sử dụng trường đã dự phòng `settings.MOODLE_SESSION` (`src/config.py:116,373`, `exclude=True`, map tới key `"moodle_session"` trên Desktop `keyring`, Android `AppSecretVault` AES-256-GCM, iOS Keychain):

1. **Cấu trúc phong bì JSON nén 2 site** (`separators=(",", ":")`, lưu cả `MOODLEID1_` để chặn spam cảnh báo đăng nhập mới trên Moodle 4.5 theo `m405/lib/moodlelib.php:4142-4170`):
   ```json
   {
     "v": 1,
     "o": "<normalized_username>",
     "s": {
       "courses": {
         "n": "MoodleSession",
         "v": "<cookie_val_26c>",
         "mid": "<MOODLEID1_val_44c>",
         "k": "<sesskey_10c>",
         "u": 12345,
         "t": 1764740000,
         "sec": 1,
         "ho": 1,
         "ss": "None"
       },
       "thnn": {
         "n": "MoodleSession",
         "v": "<cookie_val_26c>",
         "mid": "<MOODLEID1_val_44c>",
         "k": "<sesskey_10c>",
         "u": 67890,
         "t": 1764740000,
         "sec": 1,
         "ho": 1,
         "ss": "Lax"
       }
     }
   }
   ```
   - Kích thước thực đo 2 site đầy đủ: **~390 ký tự = 780 bytes UTF-16LE** (30.5% trần 2,560 bytes của `CredWriteW`). Áp đặt rào kiểm tra cứng `len(blob.encode("utf-16-le")) <= 2048` trước khi ghi; vượt ngưỡng thì từ chối ghi (giữ RAM-only).
2. **Bảo vệ chống ghi dạng văn bản thuần (Zero Plaintext)**:
   - Thêm `_NEVER_PLAINTEXT_SECRET_ATTRS = frozenset({"MOODLE_SESSION"})` vào `src/config.py`.
   - Trong `save_settings()` (`config.py:695-697`): tuyệt đối không ghi `MOODLE_SESSION` xuống `settings.json` ngay cả khi không có keyring backend (Linux headless -> chỉ lưu RAM).
   - Trong `load_settings()`: từ chối đọc/nạp `MOODLE_SESSION` nếu xuất hiện trong `settings.json` thuần.
3. **Hàm giao dịch `config.update_moodle_session(mutator, *, expected_username) -> bool`** (bắt buộc chạy off-event-loop trên worker thread / bộ xả debounced, tôn trọng kiểm tra `AndroidSecretBackend.write_all` tại `background_sync.py:485`):
   - Duy trì bộ đếm đơn điệu `_credential_epoch: int` trong `config.py`, tăng lên mỗi khi `save_settings()` thay đổi bất kỳ thông tin đăng nhập nào (`UTH_USERNAME`, `UTH_PASSWORD`, `UTH_CREDENTIALS_ORIGIN`, `PORTAL_*`) hoặc khi gọi `clear_persisted_secrets()`.
   - **Thứ tự khóa nghiêm ngặt** (khớp `save_settings():671` & `clear_persisted_secrets():749`, tuyệt đối không đảo khóa AB-BA với `hydrate_secrets()` vốn chỉ lấy `_settings_save_lock`):
     1. Lấy `_settings_io_lock` trước.
     2. Giải quyết `backend = _resolve_secret_backend()` bên ngoài `_settings_save_lock` (`:672`).
     3. Lấy `_settings_save_lock`:
        - Nếu `not _has_any_secure_backend()` -> trả `False`.
        - Đọc `epoch_before = _credential_epoch` và xác minh `settings.UTH_USERNAME.strip().casefold() == expected_username.strip().casefold()`; sai -> hủy bỏ, trả `False`.
        - Tính `new_blob = mutator(settings.MOODLE_SESSION)` (chỉ cập nhật 1 khóa site để 2 luồng `courses` và `thnn` chạy song song không ghi đè nhau).
        - Nếu `new_blob == settings.MOODLE_SESSION` -> trả `True` (no-op).
        - Kiểm `len(new_blob.encode("utf-16-le")) <= 2048`. Chụp `desired_secrets` (gồm toàn bộ `_SECRET_FIELDS` hiện hành với `"moodle_session": new_blob`). Nhả `_settings_save_lock`.
     4. Trong khi vẫn giữ **chỉ `_settings_io_lock`**:
        - Mobile (`backend is not None`): `ok = bool(backend.write_all(desired_secrets))`.
        - Desktop (`keyring`): `ok = _write_secret("moodle_session", new_blob)`.
     5. Lấy lại `_settings_save_lock`:
        - Nếu `ok` VÀ `_credential_epoch == epoch_before` VÀ `UTH_USERNAME` khớp `expected_username` -> gán `settings.MOODLE_SESSION = new_blob` (đồng bộ bộ nhớ để lần `save_settings()` sau không bao giờ ghi đè mất phiên!).
        - **Bất biến Rollback Red-Team (#11)**: Nếu `_credential_epoch != epoch_before` (người dùng đổi mật khẩu hoặc đăng xuất ngay giữa lúc I/O đang ghi `AppSecretVault`!) -> **roll back toàn bộ `_SECRET_FIELDS`** từ trạng thái `settings` hiện tại (hoặc gọi `backend.clear()` / xóa khóa nếu đã đăng xuất) **trước khi nhả `_settings_io_lock`**, ngăn `UTH_PASSWORD` cũ ghi đè mật khẩu mới!
     6. Không ghi lại `settings.json` và không phát `_notify_settings_saved()`.

#### C. `KeepAliveHTTPSHandler` (Stdlib `urllib`, 0 Cloudflare 403, chống nhiễm độc socket)
Phân tích git forensics đã chứng minh hai lần thử trước thất bại vì lý do kỹ thuật xác định: commit `b147389` truyền `ssl.create_default_context()` thô làm mất TLS ALPN `['http/1.1']` (`0x0010`) và TLS 1.3 PHA (`0x0031`) của `http.client._create_https_context(11)` (gây JA3/JA4 403); commit `89b5ae8` gọi thẳng `HTTPSConnection` bỏ qua `AbstractHTTPHandler.do_request_()` nên làm mất `Content-Type: application/x-www-form-urlencoded` trên `POST` và xuất header sai chuẩn Title-Case. Ngoài ra `client.py:534` gọi `build_opener()` mỗi request gây lãng phí **`+20.05 ms/call`** CPU Windows CryptoAPI `load_default_certs()`.

Thiết kế `src/core/moodle/keepalive_handler.py`:
- Kế thừa trực tiếp `urllib.request.HTTPSHandler`, lắp vào `build_opener(ka_handler, HTTPCookieProcessor(jar), _SameMoodleOriginRedirectHandler(origin))` **theo từng thực thể `MoodleClient`** (tuyệt đối không dùng pool toàn cục!).
- **Tương thích TLS & Header 100% chuẩn stdlib**: Gọi `super().__init__(context=None)` để cache đúng 1 đối tượng `http.client._create_https_context(11)` trên mỗi `MoodleClient`; kế thừa nguyên vẹn `AbstractHTTPHandler.do_request_()` (Title-Case headers, `Content-Type`, `Content-Length`, `Host`, `addheaders`); ủy quyền về `super().https_open(req)` nếu `req.has_proxy()` hoặc `req._tunnel_host`.
- **Hiệu năng 64 KiB**: Khởi tạo `HTTPSConnection(..., blocksize=65536)` (giảm 8x số lệnh gọi `sendall()` khi streaming upload 64 KB).
- **Cho thuê độc quyền theo luồng (Exclusive Lease)**: `queue.LifoQueue(maxsize=4)` theo khóa `(host, port)`. Khi mượn (`borrow`):
  1. Kiểm tra `idle_ttl <= 25.0s`, `sock.pending() == 0`, và dùng **`selectors.DefaultSelector()`** (thay `select.select()` vốn ném `ValueError` khi FD `>= 1024` trên Android/POSIX!) với `timeout=0.0` kiểm `EVENT_READ`: nếu socket có dữ liệu chờ (`readable=True`, bao gồm cả FIN/RST/408 lẫn TLS 1.3 `NewSessionTicket`) hoặc lỗi `OSError`/`ValueError` -> đóng ngay và loại bỏ socket trước khi gửi 1 byte nào.
  2. **Bất biến Red-Team (#7)**: Cập nhật timeout cho cả `conn` lẫn socket TLS bên dưới trên mọi lần mượn: `conn.timeout = timeout; conn.sock.settimeout(timeout)` (nếu ném `OSError` -> đóng và tạo socket lạnh mới). Không để socket probe 2.5s giết chết luồng upload/download 60s!
- **Cổng `_can_reuse()` 7 điểm chặt chẽ** (trong `_KeepAliveResponseWrapper` bọc `code`, `status`, `msg`, `reason`, `headers`, `url`, `geturl()`, `info()`, `getcode()`, `read()`, `close()`): Trả `conn` về pool **CHỈ KHI CẢ 7 ĐIỀU KIỆN ĐÚNG**:
  1. `conn is not None and conn.sock is not None`.
  2. `r.status < 400` (mọi phản hồi `>= 400` đóng socket vô điều kiện — thân lỗi `HTTPError` chưa đọc không bao giờ làm bẩn request kế tiếp).
  3. `not r.will_close and r.version == 11`.
  4. `r.isclosed()` là `True` VÀ khung truyền (framing) đã chạm EOF thật: `(r._method == "HEAD" or r.status in (204, 304))` HOẶC `(r.chunked and r.chunk_left is None)` HOẶC `(not r.chunked and r.length == 0)`.
  5. **Sửa lỗi chunked+gzip EOF (`client.py:435-436`, Red-Team #8)**: Trong `_read_html_response_bytes`, sau khi `decompressor.eof` bật, bắt buộc gọi vét `response.read(1) == b""` để tiêu thụ chunk terminator `0\r\n\r\n` cuối cùng (đảm bảo `r.isclosed() == True`) trước khi đóng wrapper.
  6. 0 ngoại lệ đọc/giải nén/vượt `max_bytes`/`UploadCancelledError`; `__del__` luôn đóng socket, không bao giờ đẩy về pool.
  7. `self._epoch == handler._pool_epoch` (`ka_handler.reset_pool()` tăng `_pool_epoch` và đóng sạch mọi socket nhàn rỗi khi `clear_session()` / đổi tài khoản / `close()`).
- **Danh sách trắng retry nghiêm ngặt (Red-Team #9)**:
  - **KHÔNG BAO GIỜ** tự retry `TimeoutError` (chú ý `issubclass(TimeoutError, OSError)` là `True` trong Python 3.10+!).
  - Chỉ được retry tối đa 1 lần trên socket lạnh mới khi gặp lỗi đóng socket ấm (`RemoteDisconnected`, `ConnectionResetError`, `BrokenPipeError`), `attempt == 0`, `was_warm == True`, `not isinstance(req.data, io.IOBase)` VÀ:
    - `req.get_method() in {"GET", "HEAD"}`, HOẶC
    - `POST /lib/ajax/service.php` (hoặc `service-nologin.php`) có thuộc tính tường minh `req._idempotent_keepalive_retry = True` — chỉ gán khi **100% phương thức trong batch** nằm trong hằng `IDEMPOTENT_READ_AJAX_METHODS`:
      ```python
      IDEMPOTENT_READ_AJAX_METHODS = frozenset({
          "tool_mobile_get_public_config",
          "core_get_string",
          "core_get_strings",
          "core_get_component_strings",
          "core_session_time_remaining",
          "core_course_get_enrolled_courses_by_timeline_classification",
          "core_calendar_get_action_events_by_timesort",
          "core_calendar_get_action_events_by_courses",
          "core_calendar_get_action_events_by_course",
          "core_calendar_get_calendar_monthly_view",
          "core_calendar_get_calendar_event_by_id",
          "core_courseformat_get_state",
          "core_course_get_updates_since",
          "core_course_get_module",
          "mod_forum_get_discussion_posts",
          "message_popup_get_popup_notifications",
          "message_popup_get_unread_popup_notification_count",
          "block_recentlyaccesseditems_get_recent_items",
          "core_course_get_recent_courses",
          "block_starredcourses_get_starred_courses",
      })
      ```
  - **Cấm retry tự động** trên `POST /login/index.php`, `savesubmission`, `confirmsubmit`, `removesubmission`, `startattempt.php`, `repository_ajax.php`, mọi thao tác ghi `draftfiles_ajax.php`, `mod/choice` `makechoice`, và `core_completion_update_activity_completion_status_manually`.
- **Cổng kiểm soát triển khai**: Hỗ trợ cờ thoát hiểm `use_keep_alive: bool = True` (chuyển về stock `HTTPSHandler` trong 1 dòng) và yêu cầu bài kiểm thử live soak 50 request hỗn hợp (`GET`/`POST`/JSON/multipart/`303`) đạt `0` HTTP 403 trên cả 2 site.

#### D. Hợp đồng `maintenance.py` & Cổng xác nhận gốc không đệ quy
1. **`src/core/maintenance.py:46-52`**: Thu hẹp `_CLOUDFLARE_CHALLENGE_MARKERS` — thay chuỗi chung chung `"cdn-cgi/challenge-platform"` (`:49`) bằng các đường dẫn challenge tương tác thực thụ (`"cdn-cgi/challenge-platform/h/"`, `"orchestrate/chl_page"`), giữ `_cf_chl_opt`, `cf-browser-verification`, `just a moment...`, `attention required! | cloudflare`. Beacon thụ động `cdn-cgi/challenge-platform/scripts/jsd/` không được làm vô hiệu hóa `detect_uth_maintenance()`. (`PortalClient` tại `portal_client.py:483-516` tự động hưởng lợi.)
2. **`MoodleClient._inspect_http_error_for_maintenance` (`src/core/client.py:752-766`)**:
   - **Thăng cấp ngay (không cần probe)**: HTTP 200 JSON `sitemaintenance` (`maintenance.py:338-351`), HTTP 503 `page-site-maintenance` (`:473-497`), hoặc HTTP 403/502/503 từ đường dẫn gốc `path in {"", "/", "/login/index.php"}`.
   - **HTTP 403 từ đường dẫn con (`path not in {"", "/", "/login/index.php"}`)**:
     - Nếu `path.startswith("/webservice/")`: không bao giờ thăng cấp trực tiếp thành bảo trì toàn site (nhanh chóng bỏ qua hoặc đẩy vào `WsCapabilityGate`).
     - Các đường dẫn con khác có thân HTML khớp `detect_uth_maintenance()`: gọi `_confirm_site_wide_maintenance()` trước khi gán `self.last_maintenance_notice` hay ném `UthMaintenanceError`:
       - **Tuyệt đối không đệ quy**: gửi 1 request giới hạn `GET {origin}/login/index.php` (`timeout=5s`, tối đa `64 KB`, `User-Agent: _DEFAULT_UA`, `Accept-Encoding: gzip`) **trực tiếp qua `_urlopen`** (giữ nguyên tương thích `monkeypatch.setattr("core.client._urlopen", ...)` trong `tests/test_uth_maintenance.py:348`), kèm khóa phòng vệ `threading.local()._in_maint_probe`.
       - **SingleFlight + Cache TTL theo origin**: cache `30s` trạng thái `"up"`, `15s` trạng thái `"maintenance"`.
       - Nếu `/login/index.php` trả 2xx/3xx không bảo trì -> lưu cache `"up"` (30s) và trả `None` (403 cục bộ bị bỏ qua, không bật popup bảo trì). Nếu trả 403/502/503 khớp `detect_uth_maintenance()` -> lưu cache `MaintenanceNotice` (15s) và ném `UthMaintenanceError`. Nếu timeout/lỗi mạng -> trả `None` (fail-safe).

#### E. `WsCapabilityGate` (Circuit Breaker theo Origin + Probe không cần đăng nhập)
- Trạng thái theo origin (`courses`, `thnn`): `CLOSED` -> `OPEN_DISABLED` (TTL **6 giờ** khi gặp `enablewsdescription`/`servicenotavailable`/`webservicedisabled` hoặc HTTP 403 chỉ ở `/webservice/*` trong khi site lên; TTL **15 phút** khi 403 mơ hồ) -> `HALF_OPEN` (SingleFlight: tối đa 1 luồng probe khi hết TTL). `thnn.ut.edu.vn` khởi tạo mặc định là `OPEN_DISABLED`.
- Lưu bền siêu dữ liệu không bí mật tại `ws_capabilities.json` (bên cạnh cache ứng dụng).
- **Probe `HALF_OPEN` 0-auth, 0-cookie, 0-session-lock**:
  - Gọi `POST {origin}/lib/ajax/service-nologin.php` với `[{"index":0,"methodname":"tool_mobile_get_public_config","args":{}}]` (`admin/tool/mobile/classes/api.php:172-261`, `ajax => true, loginrequired => false` trên cả 4.3 và 4.5).
  - Đọc thẳng `data["enablewebservices"]` (`0`/`1`) và `data["maintenanceenabled"]` (`0`/`1`) mà không cần mật khẩu, không đụng `/webservice/*`, và không tranh khóa PHP session!
  - Khi đang `OPEN_DISABLED`, `ws_gate.is_ws_available(origin)` trả `False` trong `O(1)` RAM — **0 request lãng phí** tới `/login/token.php` hay `/webservice/rest/server.php`.

---

### 5.2 Đăng nhập, Chia sẻ Phiên & Cơ chế Chống Đá Phiên (Anti-Kick Leases)

1. **Nâng cấp `MoodleClient.login(username, password, force=False, persist=True)` (`src/core/client.py:2604-2670`)**:
   - Tài khoản Demo (`is_demo_account`): giữ nguyên quy trình PBKDF2 offline + chuẩn hóa `settings.UTH_USERNAME = normalize_demo_username(...)` (`client.py:2634-2650`, đảm bảo `test_demo_service_seams.py:84-93`).
   - Nếu `ws_gate.is_ws_available(origin)` là `True` (`CLOSED`): thử `_get_ws_token()`; nếu gặp `enablewsdescription` / HTTP 403 cục bộ -> lập tức mở cầu dao `ws_gate.record_ws_disabled(...)` và rơi thẳng xuống `login_session()` ngay trong cùng lời gọi.
   - Nếu `ws_gate` là `OPEN_DISABLED`: đi thẳng vào `login_session()` (**0 RTT WS**).
   - Khi `login_session()` thành công với `persist=True`:
     - **Bắt buộc đóng dấu `settings.UTH_CREDENTIALS_ORIGIN = self.moodle_site_origin`** (khắc phục lỗi gốc `client.py:2564` chỉ đóng dấu khi gọi WS, vốn làm hỏng `UthWebViewAuthService.has_credentials()` tại `webview_auth.py:564`).
     - Xóa sạch `MOODLE_WS_TOKEN*` cũ nếu WS bị tắt.
     - Trích xuất `userid` và lưu phiên mã hóa qua `SessionStorePort`.
   - **Cô lập tuyệt đối `persist=False` (`SettingsView._handle_test_login` tại `settings_view.py:1788,2127`)**:
     - Kiểm tra `QuizSessionLease` trước — nếu đang có phiên thi hoạt động, từ chối và trả lỗi `quiz_session_active` để không đá phiên thi.
     - Chạy đăng nhập thử trên **`CookieJar` tạm + `KeepAliveHTTPSHandler` tạm** (đóng kết nối trong `finally:`), tuyệt đối không chạm `self._cookie_jar`, `self._sesskey`, hay `settings` toàn cục!
   - Cập nhật `login_dialog.py:190-196` hiển thị thông báo phân tách rõ ràng theo `_last_login_error`: `maintenance`, `quiz_session_active`, `network_error`, `invalid_credentials` (chấm dứt báo sai `"Sai MSSV hoặc mật khẩu"`).
   - Cập nhật các cổng kiểm tra `MOODLE_WS_TOKEN` còn sót: tách `app_controller.py:5956-5963` (`_has_detail_prefetch_credentials`) thành **`can_fetch_activity_detail()`** (trả `True` khi `can_access_web_session()` cho mở chi tiết theo yêu cầu) và **`should_background_prefetch_details()`** (chỉ trả `True` khi WS đang hoạt động; **BẮT BUỘC `False` ở chế độ Non-WS**, xem Mục 5.8 #1); cập nhật `app_controller.py:6640-6646` và `settings_view.py:1841-1845` (`has_persisted_auth`).

2. **Tách biệt `can_authenticate_html_session()` và `can_access_web_session()` (`src/core/client.py:913-959`)**:
   - Giữ nguyên `can_authenticate_html_session() == False` trong Demo Mode (giữ chặt rào chặn WebView SSO & live QuizPlayer trong `test_demo_gui_guards.py`).
   - Thêm thuộc tính/hàm `client.can_access_web_session() -> bool`:
     - Nếu `is_demo_mode`: trả `True` khi có thông tin đăng nhập Demo hợp lệ.
     - Ngược lại: trả `self.can_authenticate_html_session() or self._stored_credentials_match_site()` (cho phép người dùng cũ nâng cấp có `UTH_CREDENTIALS_ORIGIN == ""` vẫn truy cập được `courses` trong khi vẫn an toàn với `thnn` qua UTH SSO khi `UTH_CREDENTIALS_ORIGIN` đã được đóng dấu).
   - Dùng `can_access_web_session()` tại `DetailView._client_matches_native_submission_site`, `SubmissionWorkflow`, `DataOrchestrator.fetch_full_details`, `AppController.can_fetch_activity_detail` (chỉ mở theo yêu cầu — không dùng để bật background detail HTML prefetch), và `remove_assignment_submission`.

3. **Trích xuất `userid` 0-RTT & Phục hồi phiên lạc quan (Optimistic Restore)**:
   - Ngay từ HTML phản hồi sau `POST /login/index.php -> 303 -> /my/courses.php` (`post_html`), trích `M.cfg.sesskey` và trích `userid` bằng regex **`data-user-?id="(\d+)"`** (khớp cả `data-user-id` có gạch nối của `edly` 4.3 `courses` lẫn `data-userid` của 4.5 `thnn`) kết hợp `M.cfg.userId` (xác thực `uid > 1`). **0 GET `/my/` phụ**.
   - Fallback uy tín khi `post_html` không có `userid`: gọi `core_session_time_remaining` -> trả `{"userid": int, "timeremaining": int}`.
   - **Quy ước `?nosessionupdate=1`** (`lib/ajax/service.php:37-39`, `manager.php:471-512`): **Bỏ** `?nosessionupdate=1` cho mọi AJAX bình thường (để Moodle tự gia hạn phiên 3600s cách nhau tối thiểu 20s); chỉ dùng `?nosessionupdate=1` cho passive probe không muốn kéo dài idle timeout.
   - **Optimistic Restore khi khởi động**: Nạp `MoodleSession` + `MOODLEID1_` + `sesskey` + `userid` từ `SessionStorePort` vào `_cookie_jar` ở RAM (0 RTT kiểm tra lúc khởi động); request Tier-1 AJAX đầu tiên tự xác thực — chỉ kích hoạt 1 lần SingleFlight relogin nếu máy chủ báo hết phiên.

4. **SingleFlight `login_session(stale_generation=...)` & Diệt Thundering Herd (`src/core/client.py:1816-1851`)**:
   - Bổ sung tham số `stale_generation: int | None = None` và hàng đợi coalescing `_InflightLogin` (dùng `threading.Event`) bên trong `login_session()`.
   - Khi luồng bị báo hết phiên ở thế hệ `gen = self._session_generation`, luồng gọi `login_session(stale_generation=gen)`. Sau khi giành được `_login_lock`, nếu `self._session_generation > stale_generation` và phiên hiện tại còn sống -> trả `True` ngay (**0 lần đăng nhập thừa**). Các luồng đến cùng lúc chờ chung 1 `_InflightLogin` event.
   - Cập nhật mọi vị trí gọi `login_session(force=True)` không điều kiện tại `client.py:1221,1445,1679,2152,3094`, `providers.py:597`, `data_orchestrator.py:576` sang cơ chế `stale_generation`.
   - Thêm **`sessionipnomatch2`** (xảy ra dưới `$CFG->tracksessionip` khi đổi Wi-Fi ↔ 4G hoặc bật/tắt VPN, `manager.php:591-624`) vào `_is_ajax_session_error()` và kiểm tra hết phiên HTML -> kích hoạt SingleFlight relogin + bắn tín hiệu đồng bộ lại cookie WebView.

5. **Cơ chế Chống Đá Phiên: `QuizSessionLease` + `InteractiveWebSessionLease`**:
   - Dưới `$CFG->limitconcurrentlogins = 1` (`manager.php:937-977` / `1009-1054`), Moodle luôn giữ phiên **mới nhất** và **giết sạch phiên cũ hơn** ngay khi có `POST /login/index.php` thứ 2. Clone cùng 1 `MoodleSession` giữa `urllib` và WebView là an toàn 100% (Moodle không kiểm tra User-Agent trong `manager.php`, không xoay `sesskey`, không `session_regenerate_id` giữa phiên).
   - **Mở rộng `QuizSessionLease` cho CẢ `courses` và `thnn`**:
     1. Trong `call_ajax_api` (`client.py:2064-2067`) và `fetch_grade_report_html` (`:2148-2151`): không xóa `self._sesskey = ""` khi `_is_quiz_session_leased(session_key)` đang bật.
     2. Trong `DataOrchestrator`: áp dụng hoãn đồng bộ bảo toàn cache (`quiz_session_active`) cho **cả `courses`** (tương tự THNN tại `data_orchestrator.py:522-555`), đồng thời chặn timer refresh ở `ActivitySyncCoordinator.can_sync_provider` + grade/course background refresh khi bất kỳ `QuizSessionLease` nào đang hoạt động.
     3. **Xóa `isolated_jar` login thứ 2 tại `client.py:3206-3232` (`remove_assignment_submission`)**: tái sử dụng phiên ấm của `self` thay vì đăng nhập một phiên riêng gây đá `self._cookie_jar` và WebView!
   - **Bổ sung `InteractiveWebSessionLease` cho `CoursesWebViewPane`**:
     - Bộ đếm tham chiếu mềm trên `MoodleClient` khi `WindowsWebView2Dock` / WebView Moodle đang mở.
     - Mọi kiểm tra định kỳ phải dùng `core_session_time_remaining` (tuyệt đối không blind `force=True` khi phiên còn sống); chỉ đăng nhập lại khi máy chủ xác nhận hết phiên và phát hook `session_refreshed` để `WindowsWebView2Dock` đồng bộ lại cookie mới.

6. **Xóa sạch Hoàn toàn khi Đăng xuất / Đổi tài khoản (Complete Wipe — Red-Team #13)**:
   - **`app_controller.py:1869-1889` (`_handle_logout_async`)**: Gọi `config.clear_persisted_secrets()` (xóa khóa keyring cũ + fallback `clear_app_secrets()`) song song với việc ghi `settings.json` rỗng.
   - **`login_dialog.py:136-170` + `app_controller.py:1412,1485`**: Gọi `_invalidate_active_webviews_before_credential_mutation()` và dọn phiên tài khoản cũ **TRƯỚC** khi xác thực tài khoản mới; trong `_teardown_account_session`, chỉ xóa RAM `client` khi `_session_owner != new_username` (tránh vô tình xóa phiên vừa đăng nhập xong 0.7s trước!), luôn xóa keyring/vault tài khoản cũ và gọi `ka_handler.reset_pool()`.
   - **Ép xóa WebView2 & Mobile `CookieManager` (`quiz_player_view.py:1686`, `quiz_profile_storage.dart:253`)**: Thêm tham số `force=True` cho đường dẫn logout trên `clear_persisted_sessions` / `UthQuizSessionCleaner.clear_sessions` để môi trường WebView2 đang mount và `CookieManager` dùng chung trên Android/iOS (bao gồm cả `UthAppWebView` dù người dùng chưa từng mở `QuizPlayerView`!) luôn bị xóa sạch một cách tất định.
   - **Mobile**: Khi đăng xuất/đổi tài khoản thật (không phải thiếu WS token), tiếp tục gọi đầy đủ `logout()` xóa Room DB + `AlarmManager` + `CredentialVault` + `AppSecretVault` + `receiptsKey`.

---

### 5.3 Đồng bộ Thống nhất Tier-1 / Tier-2, Khóa học, Tệp & Bảng điểm

#### A. Chính sách Đồng thời Khớp Khóa Phiên PHP (Concurrency Map)
Kiểm chứng mã nguồn `MOODLE_403_STABLE` & `MOODLE_405_STABLE` (`lib/classes/session/manager.php:120-185`): `$CFG->enable_read_only_sessions` mặc định **TẮT**; toàn bộ 10 trang HTML Moodle và hầu hết các RPC sync cốt lõi đều giữ **khóa ghi phiên PHP độc quyền** cho tới `shutdown_manager`. Duy nhất `/pluginfile.php` và `repository/upload/lib.php:85` gọi `\core\session\manager::write_close()` trước khi truyền dữ liệu.

| Lớp tác vụ | Mức song song tối ưu | Lý do kỹ thuật |
|---|---|---|
| **Xuyên origin** (`courses` \|\| `thnn` \|\| `portal`) | **3 luồng song song** | 3 phiên/origin độc lập, 0 khóa chung. |
| **Cùng origin HTML & AJAX xác thực** | **`max_workers = 1`** trên 1 socket `KeepAliveHTTPSHandler` ấm | Keep-Alive đã triệt tiêu độ trễ TLS; chạy 1 luồng + AJAX batching đạt thông lượng máy chủ cực đại với 0 hàng đợi khóa PHP và nhường ưu tiên `< 1ms` cho thao tác click foreground của người dùng. |
| **Tải tệp `/pluginfile.php` & ảnh mô tả & Upload `repository_ajax.php`** | **`max_workers = 2–3`** trên Keep-Alive | Máy chủ đã gọi `write_close()` sớm -> streaming song song 100% không chặn phiên. |
| **Probe không cần auth `service-nologin.php`** | Không giới hạn khóa phiên | `NO_MOODLE_COOKIES`, không khóa phiên. |

#### B. Tier-1 Batched AJAX (`POST /lib/ajax/service.php?sesskey=<sk>&info=<tag>`)
- **Headers bắt buộc**: `Content-Type: application/json`, **`Accept-Encoding: gzip`** (bổ sung vào `client.py:2009-2014` — đã đo thực tế giảm **93.9%** trên `courses`: `859 KB -> 52 KB`, và **90.1%** trên `thnn`: `50 KB -> 5 KB`!), `X-Requested-With: XMLHttpRequest`, `User-Agent: _DEFAULT_UA`.
- **Cấu trúc mảng batch (0-based sequential `index: 0..N-1`)**:
  - `[0]` `core_session_time_remaining`: `{}` -> xác thực `userid` + `timeremaining`.
  - `[1]` `core_course_get_enrolled_courses_by_timeline_classification`: `{"classification": "allincludinghidden", "limit": 0, "offset": 0, "sort": "fullname"}`.
    - Lưu ý đã xác minh: `limit=0` là không giới hạn tới `COURSE_DB_QUERY_LIMIT=1000` (trả đủ 46/46 khóa trên `courses` và 3/3 khóa trên `thnn`, thay vì `"all"` bỏ sót 35 khóa ẩn). Nếu `nextoffset - offset >= 1000`, phân trang tiếp bằng `offset = data["nextoffset"]` (sửa lỗi `offset += limit` của `ThnnCourseProvider`).
    - Không dùng `core_course_get_enrolled_courses_with_action_events_by_timeline_classification("allincludinghidden")` (đo live tốn `8.75s`!).
  - `[2]` `core_calendar_get_action_events_by_timesort`: `{"timesortfrom": month_minus_1_start_ts, "timesortto": window_end_ts, "limitnum": 50}` (phân trang tiếp theo `aftereventid = lastid` nếu trả đủ 50 sự kiện). **Đồng bộ cửa sổ từ `month_-1`** (`month_minus_1_start_ts`, khớp với `monthly_view` ở `[3..3+K]` với +0 HTTP request) để các bài tập cuối tháng trước (ví dụ 29/11 khi đồng bộ ngày 03/12) còn cho nộp muộn vẫn nhận `action.actionable == True` -> `late_status = "late_allowed"` (`[ NỘP MUỘN ]`).
  - `[3..3+K]` `core_calendar_get_calendar_monthly_view`: `{"year": Y, "month": M, "courseid": 1, "includenavigation": false, "mini": false}` cho từng tháng trong cửa sổ `[month_-1 .. month_+FETCH_MONTHS]`.
    - Đường dẫn lấy dữ liệu: `data["weeks"][*]["days"][*]["events"][*]`.
    - **Khử trùng lặp bắt buộc**: `week_exporter.php:228-246` lặp sự kiện nhiều ngày (`timeduration > 0`) trên mọi ngày -> dedup tuyệt đối theo **`int(event["id"])`** (fallback `(origin, url, eventtype)`).
    - **Trường URL chuẩn**: Bắt buộc lấy **`event["url"]`** (`/mod/<mod>/view.php?id=<cmid>`), **KHÔNG** lấy `event["viewurl"]` (trỏ vào `/calendar/view.php?view=day...`).
    - **Bộ lọc sự kiện**: Giữ khi `bool(event.get("modulename"))` VÀ `eventtype != "gradingdue"`. Đặc biệt: sự kiện **`quiz:open`** (24 sự kiện live trên `courses`) chỉ dùng để điền `open_time` / huy hiệu mở bài, **TUYỆT ĐỐI KHÔNG** coi là hạn chót nộp bài! Ánh xạ sạch `groupselect:due` và `googlemeet:googlemeet_event`.
- **Chống ngắn mạch giữa batch (Mid-Batch Short-Circuit — Red-Team #10)**:
  - Trên `/lib/ajax/service.php`, PHP thực thi `break;` ở mục đầu tiên có `error: true`, trả về mảng bị cắt cụt `len(resp) < len(reqs)`.
  - Quy tắc bắt buộc trong `call_ajax_batch(calls)`: Không bao giờ xếp RPC tùy chọn/dễ lỗi (như `core_course_get_updates_since` của từng khóa hoặc `event_by_id`) trước các RPC Tier-1 lõi; luôn kiểm `len(resp) == len(reqs)`, nếu bị cắt cụt thì cô lập mục lỗi `len(resp) - 1` và chạy lại (replay) phần dư `len(resp)..N-1`!
  - Khi mục đầu trả `servicerequireslogin`, `invalidsesskey`, hoặc `sessionipnomatch2` -> gọi SingleFlight `login_session(stale_generation=gen)` rồi chạy lại batch an toàn (Moodle xác thực trước khi chạy bất kỳ phương thức nào).
- **Suy luận trạng thái tức thì từ Tier-1**:
  - Gộp `monthly_view` + `action_events_by_timesort` theo `(origin, cmid, eventtype)`.
  - Với `assign` có mặt trong `action_events`:
    - `submission_status = "not_submitted"` (sẽ tinh chỉnh thành `"draft"` ở Tier-2 nếu có bản nháp).
    - `now < duedate` -> `late_status = "open"`.
    - `now >= duedate` và `action.actionable == True` -> **`late_status = "late_allowed"`** (với `cutoff_date = 0`, đã xác minh `activity_time_policy.py:43` hỗ trợ sẵn).
    - `now >= duedate` và `action.actionable == False` -> **`late_status = "closed"`**.
  - Lưu ý thực tế về `message_popup_get_popup_notifications`: `ajax => true` và chạy được trên 2 site nhưng `courses` luôn trả 0 thông báo còn `thnn` chỉ có cảnh báo `moodle:newlogin` -> **không dùng thay thế `GradeMonitor` hay lịch đồng bộ**.
  - **Cấm tuyệt đối** gọi `core_course_get_enrolled_users_by_cmid` (PII sinh viên cùng lớp, Red-Team #12).

#### C. Tier-2 Hydration & Delta Pruning (`core_course_get_updates_since`)
Bắt buộc hoàn tất Tier-2 **trước khi** kích hoạt `NotificationPolicy` và `import_activities` (vì `NotificationPolicy` trên Desktop/Android/iOS đều loại bỏ cảnh báo `courses` nếu `submission_status == "unknown"`).

1. **Delta Pruning (`core_course_get_updates_since`)**:
   - Batch cho các khóa đang có hoạt động trong cửa sổ, truyền `filter=["configuration", "completion", "gradeitems"]` (bỏ qua quét `fileareas`/`comments`/`outcomes` nặng CSDL trong khi `assign_submission`/`assign_grades`/`quiz_attempts`/`quiz_grades` vẫn luôn chạy).
   - **Chống lệch đồng hồ**: Tính `$since` bằng **HTTP `Date:` header của máy chủ Moodle trừ `60s`** (không dùng `time.time()` cục bộ).
   - Bỏ qua cảnh báo lành tính `warningcode == "missingcallback"` (`mod_attendance`, `mod_groupselect`, `mod_googlemeet`).
   - **Bù điểm mù bắt buộc**: `assign_check_updates_since` chỉ truy vấn `userid = :userid` nên bỏ sót nộp bài nhóm (`userid = 0`), gia hạn riêng (`{assign,quiz}_overrides`) và module mới mở khóa điều kiện -> bắt buộc chạy **đối chiếu Tier-2 toàn phần mỗi 10–15 phút**, khi người dùng bấm làm mới thủ công, và ngay sau khi nộp bài / đóng Quiz.
2. **Hydrate Assignment (`GET /mod/assign/index.php?id=<cid>`)**:
   - 1 GET/khóa có bài tập cần kiểm (áp dụng mọi user/group override và nhóm).
   - Neo cột động bằng ô chứa `a[href*="mod/assign/view.php?id="]` (chịu được bảng 4 cột `usesections=false` lẫn 5 cột `usesections=true`: `due=+1`, `status=+2`, `grade=+3`), bỏ qua hàng `'hr'` (`colspan`) và hàng giữ chỗ `href=""`.
   - Quy tắc phi ngôn ngữ ưu tiên: nếu ô `grade` không rỗng và không thuộc `{"-", "–", "—"}` -> nâng ngay lên **`graded`**.
   - Cập nhật đủ bộ chuỗi sống `en` + `vi` vào `src/core/activity_status.py:23-57`:
     - `not_submitted`: `'no submission'`, `'không có bài nộp'`, `'no submissions have been made yet'`, `'nothing has been submitted for this assignment'`, `'không có bài nộp nào cho bài tập này'`, `'no attempt'`, `'không làm lại'`, `'reopened'`, `'đã mở lại'`.
     - `draft`: `'draft (not submitted)'`, `'bản nháp (chưa nộp)'`.
     - `submitted`: `'submitted for grading'`, `'đã nộp để chấm điểm'`.
     - `graded`: `'graded'`, `'đã cho điểm'`.
     - Không yêu cầu nộp trực tuyến: `'this assignment does not require you to submit anything online'`, `'bài tập này không yêu cầu bạn nộp bài trực tuyến'`.
   - Nếu một dòng vẫn ra `unknown` -> fallback cục bộ sang `GET /mod/assign/view.php?id=<cmid>` (có CSS class phi ngôn ngữ).
3. **Hydrate Quiz (Phân nhánh chuẩn xác 4.3 vs 4.5 & Giới hạn chống cào quiz cũ)**:
   - **Phạm vi fallback `GET /mod/quiz/view.php?id=<cmid>` (áp dụng cả 2 site, Mục 5.8 #3)**: Chỉ gọi `GET /mod/quiz/view.php` trong Tier-2 cho các quiz thuộc `[month_0 .. month_+FETCH_MONTHS]`, HOẶC có mặt trong `action_events`, HOẶC khi người dùng bật `INCLUDE_PAST_DUE=True`. **TUYỆT ĐỐI KHÔNG** cào `quiz/view.php` cho các quiz `month_-1` đã đóng có ô điểm trống khi `INCLUDE_PAST_DUE=False`.
   - **Trên `thnn.ut.edu.vn` (Moodle 4.5)**: **BỎ QUA hoàn toàn `/mod/quiz/index.php`** (lỗi PHP fatal live `TypeError: grade_out_of::__construct(): Argument #1 ($quiz) must be of type stdClass, string given` tại `mod/quiz/index.php:165` khi quiz đã có điểm!). Hydrate các quiz thuộc phạm vi trên trực tiếp bằng `GET /mod/quiz/view.php?id=<cmid>` qua `parse_quiz_overview_html()` (hoặc đối chiếu điểm qua `/grade/report/user/index.php`).
   - **Trên `courses.ut.edu.vn` (Moodle 4.3)**: Gọi `GET /mod/quiz/index.php?id=<cid>`, **BẮT BUỘC `urljoin(final_url, href)`** (vì 4.3 xuất đường dẫn tương đối `href="view.php?id=<cmid>"`!). Ô điểm khác rỗng -> `graded`. **Ô điểm rỗng KHÔNG BAO GIỜ gán là `not_submitted`** (vì quiz ẩn điểm, tự luận chưa chấm, hoặc đang `inprogress` đều để ô rỗng): kiểm tra chéo `action_events` (nếu còn mở và có trong `action_events` -> chưa xong), chỉ các quiz mơ hồ thuộc phạm vi trên mới gọi `GET /mod/quiz/view.php?id=<cmid>`.
4. **Cập nhật các điểm khớp thẻ nguồn (Source Tag Coupling)**:
   - `src/gui/controllers/refresh_coordinator.py:90-100`: đổi điều kiện cứng `item.get("source") == "ws_api"` sang frozenset các nguồn action-event chưa xác minh (hoặc luôn gắn `submission_status="unknown"` cho đến khi Tier-2 xác minh).
   - `src/core/notification_types.py:39,48` & `extensions/flet_uth_background_sync/.../ios/Classes/UthBackgroundSyncPlugin.swift:533`: luôn đóng dấu `"site_identity": "courses"` và bổ sung thẻ nguồn mới (`"ajax_api"`, `"web_assign_api"`, `"web_quiz_api"`) vào `_COURSES_SOURCES`.
   - Cân nhắc nâng `ACTIVITY_CATALOG_VERSION = 4` (`src/core/data_cache.py:51`) khi định dạng siêu dữ liệu hydration thay đổi.

#### D. Khóa học (`MoodleWebCourseProvider` — Thống nhất `Courses` & `THNN`)
1. **Khung cấu trúc `core_courseformat_get_state` + Làm giàu HTML (`coursedisplay=1`)**:
   - Đã chứng minh **4/5 khóa đang học trên `courses.ut.edu.vn` bật `coursedisplay=1`**, làm `GET /course/view.php?id=<cid>` bỏ sót **63%–100%** module!
   - Do đó `fetch_course_sections(course_id)` **BẮT BUỘC dùng `core_courseformat_get_state` làm khung cấu trúc chính** (100% sections và CMs), **BẮT BUỘC gọi `html.unescape()`** trên `sectionurl` và `cm.url` (vì 4.3 xuất `&amp;` nguyên văn trong JSON, 346/412 section live bị dính!), chú ý `cm.module` là tên loại nội bộ còn `cm.modname` là nhãn dịch, và ID ở dạng chuỗi cần ép `int`.
   - Gộp làm giàu HTML từ `GET /course/view.php?id=<cid>` (chỉ các section hiển thị) và lazy-fetch `GET sectionurl` khi người dùng bung một section `coursedisplay=1` có `hassummary` hoặc `mod_label` (lưu cache `CourseCacheStore`). Hỗ trợ `core_course_get_module(id=cmid)` (`~113–185ms`, `~1 KB` gzip) cho làm mới O(1) 1 module đơn lẻ sau khi tick hoàn thành!
   - **Phạm vi DOM bắt buộc chống ô nhiễm `edly`**: Luôn thu hẹp tìm kiếm vào `root = soup.select_one("#region-main") or soup` (fallback `soup` cho `<frameset>` và unit test tối giản); tiêu đề hoạt động lấy từ `div[role="main"] h2` bỏ qua `.sr-only`/`.accesshide` (tránh `<h2>Các khối</h2>` / `<h2>Dàn bài theo chủ đề</h2>` và 2 thẻ `<h2>{{sitename}}</h2>` của `edly`, sửa `activity_service.py:996,1116,1210` & `providers.py:801`).
   - **Completion & `mod_label`**: Phân biệt chính xác manual completion qua `button[data-action="toggle-manual-completion"][data-cmid]` (`completion_mode=1`) và automatic completion qua **`div[data-region="completionrequirements"]`** (KHÔNG dùng `.automatic-completion-conditions` trên `course/view.php`!). Lấy nội dung `mod_label` từ `.activity-altcontent` + `.no-overflow` (4.3 `edly` không có `.contentwithoutlink`).
2. **Xử lý Moodle 4.5 `mod_subsection` (Delegated Sections)**:
   - Từ `core_courseformat_get_state`: lập chỉ mục các section ủy quyền (`component == "mod_subsection"` hoặc có `parentsectionid`) theo `id`, loại chúng khỏi danh sách section cấp cao; khi duyệt `cmlist` của section cha, hễ gặp `cm` có `module == "subsection"` hoặc `hasdelegatedsection == True` thì **bung tuyến tính `cmlist` của section ủy quyền** vào đúng vị trí đó (giữ `subsection_title` làm tiền tố/nhóm, 0 module trùng lặp, 0 thay đổi schema `CourseCacheStore`).
   - Khi làm giàu từ HTML `course/view.php`: lập chỉ mục `li[data-for="cmitem"]` theo `data-id`, bỏ qua `modtype_subsection`, tuyệt đối không thu thập đệ quy qua ranh giới `.delegated-section`, và đọc `.summary` chỉ từ `div[data-for="sectioninfo"]` trực tiếp của mỗi section.
3. **Các hoạt động trong khóa (`CourseActivityService` & `_WEBVIEW_ACTIVITY_MODS`)**:
   - **`core_completion_update_activity_completion_status_manually`** & **`core_course_get_updates_since`**: chạy trực tiếp qua `/lib/ajax/service.php` trên **CẢ 2 site** (`courses` & `thnn`).
   - **`mod_forum_get_discussion_posts`**: chạy trực tiếp qua `/lib/ajax/service.php` trên **CẢ 2 site** (khắc phục lỗi THNN trả `[]` tại `activity_service.py:1930`).
   - **`mod_choice`** (`activity_service.py:1518-1626`): thêm `parse_choice_html()` + `POST /mod/choice/view.php` (`id`, `sesskey`, `action=makechoice`, `answer` radio hoặc `answer[]` checkbox; xóa chọn qua `GET ?id=<cmid>&action=delchoice&sesskey=...`; nhận `#yourselection` khi chỉ đọc), fallback WebView nếu form không chuẩn.
   - **`mod_attendance`** (`activity_service.py:1392-1454`): bắt buộc gắn **`&view=5`** ("All") vào `/mod/attendance/view.php?id=<cmid>&view=5` (khắc phục mặc định lọc tháng hiện tại trả `0` buổi trên THNN!).
   - **`mod_folder`**: khi `FOLDER_DISPLAY_INLINE` tự redirect về `/course/view.php?id=<cid>#section-<N>`, cào `.foldertree` giới hạn chặt trong `li[data-for="cmitem"][data-id="<cmid>"]`.
   - **Mở rộng `_WEBVIEW_ACTIVITY_MODS`** (`src/core/courses/providers.py:105-120`): bổ sung **`glossary`**, **`data`**, **`hvp`**, **`turnitintooltwo`**, **`bigbluebuttonbn`**, **`questionnaire`** bên cạnh `vpl` (44 bài lab CS live), `feedback` (27 live), `scorm`, `h5pactivity`, `lti`, `lesson`, `workshop` để mở in-app với cookie SSO thay vì đẩy ra trình duyệt ngoài. Giữ cơ chế giải mã link phòng họp trực tiếp `mod_googlemeet`.
4. **Sửa lỗi khớp `Portal <-> THNN` & Phân loại Học kỳ (`shortname_parser.py` & `catalog_service.py`)**:
   - `src/core/courses/shortname_parser.py:16,20`: đổi `HK(?:I{1,2}|H|HE|3)` thành **`HK(?:I{1,3}|H|HE|3)`** và thêm `"HKIII": 1` vào `_TERM_ORDER` (`:64`), `"HKIII": "HK Hè"` vào `_TERM_DISPLAY` (`:65`), kèm fallback đọc `coursecategory` (`HKHE-2526-...`) để `[THNN]_HKIII2025-2026_*` không còn rơi xuống `"Khác", (0, 0)`.
   - `shortname_parser.py:23`: mở rộng `_CODE_RE` hỗ trợ thêm mã 8 chữ số (`00612437`) và mã chữ-số THNN (`TT0445`, `TT0331`), đồng thời bóc hậu tố tên lớp khỏi `display_name` (`"General English 4 - TT0445"` -> `"General English 4"`).
   - `src/core/courses/catalog_service.py:138-152`: khi đối chiếu với Portal `maHocPhan` (độ dài 4–6 như `"TT04"`, `"006124"`), cho phép khớp `c_code.startswith(p_code)` với `len(p_code) >= 4` và/hoặc khớp trực tiếp `course.idnumber` theo mẫu `<idDot><maHocPhan><suffix>` (ví dụ `76TT0445`, `7600612437`).

#### E. Tệp, Đính kèm & Ảnh mô tả (`/pluginfile.php` + `?forceview=1`)
1. **Chuẩn hóa URL & Tải theo phiên (`client.py:3011-3165`, `providers.py:517-561`)**:
   - Mọi URL `/webservice/pluginfile.php/...` (kể cả đã lưu cũ trong `CourseCacheStore`) chuẩn hóa ngay thành `/pluginfile.php/...` và xóa tham số `token=`.
   - Chuyển toàn bộ tải tệp sang `download_session_file*` (64 KB streaming, origin-pinned, không khóa PHP session).
   - **Rào kiểm tra `Content-Type` (`client.py:3083-3123`)**: Từ chối phản hồi có `Content-Type: text/html` khi tải tệp nhị phân (`.pdf`, `.docx`, `.pptx`, `.zip`, ảnh...) để không ghi đè trang lỗi HTML vào `PreviewFileCache`.
2. **Giải quyết triệt để lỗi `> 2 MiB` và tải kép ở `resolve_module_attachments` (`providers.py:753-808`)**:
   - **Cấm prefetch nền** `mod/resource/view.php` và `mod/url/view.php` (vì `view.php:58` / `:52` ghi nhận `resource_view()`/`url_view()` completion!). Chỉ gọi khi người dùng bấm mở tệp.
   - Gọi `GET /mod/resource/view.php?id=<cmid>&forceview=1` (vượt qua redirect tải file nhị phân) và quét đủ **7 CSS selector** theo thứ tự ưu tiên:
     1. `.resourceworkaround a[href*='pluginfile.php']` (`OPEN`/`DOWNLOAD`/`NEW`/`POPUP`)
     2. `object#resourceobject[data*='pluginfile.php']` (+ `<param name="src">`, `EMBED` PDF)
     3. `iframe#resourceobject[src*='pluginfile.php']` (**bắt buộc xóa tham số `?embed=1`** trước khi tải!, `EMBED` general)
     4. `img.resourceimage[src*='pluginfile.php']` (`EMBED` ảnh — không có thẻ `<a>`)
     5. `frame[src*='pluginfile.php']` (`FRAME` `<frameset>` — dùng `soup` khi không có `#region-main`)
     6. `source[src*='pluginfile.php']` (`EMBED` audio/video)
     7. Fallback trong `#region-main` (hoặc `soup`): `a[href*='pluginfile.php']`
3. **Ảnh mô tả nội tuyến (`src/gui/core/utils.py:612-775`)**:
   - Xóa đoạn viết lại `/pluginfile.php` -> `/webservice/pluginfile.php` (`:651`) và `?token=` (`:714`).
   - Cho phép cả hai origin `courses.ut.edu.vn` và `thnn.ut.edu.vn`, tải ảnh qua `client.download_session_file(..., max_bytes=8 * 1024 * 1024)`.
   - Trong chi tiết bài tập (`DataOrchestrator.fetch_full_details`), trích xuất thêm tệp đính kèm đề bài của giảng viên (`mod_assign/introattachment`) nằm trong `#intro` / `.activity-description`.

#### F. Bảng điểm Thống nhất (`table#overview-grade` & `table.user-grade`)
1. **Tổng quan điểm các môn (`GET /grade/report/overview/index.php` — Dual-Site `courses` + `thnn`, thay thế `gradereport_overview_get_course_grades`)**:
   - Nâng cấp `GradeMonitor` (`DataOrchestrator.check_grade_changes()`, `src/core/grade_monitor.py`) poll `/grade/report/overview/index.php` trên **CẢ HAI site `courses.ut.edu.vn` và `thnn.ut.edu.vn`** (chỉ chạy nền ngoài đường găng Dashboard vì live trên `courses` mất `~2.29s`, và tôn trọng `QuizSessionLease` / `InteractiveWebSessionLease` của từng site).
   - Phạm vi cứng vào **`table#overview-grade`** (tránh dính `print_teacher_table()` nếu tài khoản có vai trò trợ giảng), bỏ qua các hàng `tr.emptyrow` (27 hàng trên THNN).
   - Trích `course_id` từ tham số `id=(\d+)` trên **CẢ** `a[href*='course/user.php']` (Moodle site-context mặc định trả `/course/user.php?mode=grade&id=<cid>&user=<uid>`) **LẪN** `a[href*='grade/report/user']`.
   - **Namespace khóa snapshot & Di trú ngược không bắn thông báo giả (`grade_monitor.py:65,93-120`, Mục 5.8 #4)**: Đặt khóa trong `grade_snapshot_<digest>.json` theo chuẩn `"{site_id}:{course_id}"` (ví dụ `"courses:30418"`, `"thnn:4377"`). Khi `_load_snapshot()` đọc tệp cũ, tự động di trú tại chỗ mọi khóa số trần legacy `"<course_id>"` -> `"courses:<course_id>"` mà **tuyệt đối không phát thông báo thay đổi điểm giả** trong lần nâng cấp đầu tiên!
2. **Điểm thành phần từng môn (`GET /grade/report/user/index.php?id=<cid>`)**:
   - Hợp nhất `ThnnCourseProvider.fetch_course_grades` (`providers.py:810-870`) và `src/core/course_grade_scraper.py` vào một bộ phân tích chung:
     - Duyệt chặt `table.user-grade tbody tr` và **yêu cầu `th[id^="row_"]`** (trích `grade_item.id` từ `^row_(\d+)_\d+$`, tự động loại bỏ `<thead>` và các hàng `th.category` rỗng).
     - Phân loại 100% phi ngôn ngữ qua class của thẻ `div` bên trong `th.column-itemname`: **`div.courseitem`** -> `is_course_total=True`, **`div.categoryitem`** -> `is_category=True`, **`div.item`** -> mục điểm thường; fallback kiểm tra **`baggb` / `baggt` / `level1` trên thẻ `<th>`** (KHÔNG bao giờ kiểm tra trên `<tr>`!).
     - Lấy tên sạch từ `.rowtitle` (fallback `a.gradeitemheader`), loại bỏ nhãn loại chữ hoa (`span.d-block.text-uppercase.small` / `span.dimmed_text`).
     - Trước khi đọc điểm ở `td.column-grade`: xóa `.action-menu, .moodle-actionmenu, .gradestatus, .accesshide, .sr-only, .visually-hidden` (chấm dứt lỗi Moodle 4.5 `"6.5 Grade analysis"` / `"Phân tích điểm"`).
     - Nếu `td.column-grade` có class `datesubmitted` hoặc `gradingerror` -> coi là chưa có điểm `""` (tránh `_parse_float` đọc nhầm ngày thành điểm số). Chuẩn hóa dấu thập phân `,` -> `.` cho THNN `vi_VN`.
     - Thêm `'tổng khóa học'` vào `src/core/grade_rows.py:20-26`; cập nhật `src/core/course_grades_service.py:70` lấy danh sách khóa `"inprogress"` qua AJAX `core_course_get_enrolled_courses_by_timeline_classification`.

#### G. Rò rỉ JWT Portal & 2 Lỗi phụ Độc lập
1. **Rò rỉ JWT 544 ký tự từ Portal (`src/core/today_schedule.py:52`, Red-Team #12)**:
   - Đánh dấu `link: str = field(default="", repr=False)` và `meeting_url: str = field(default="", repr=False)` trong `ClassSession`.
   - Viết hàm vệ sinh URL cắt bỏ hoàn toàn tham số `?token=...` (JWT 3 đoạn 544 ký tự trả về từ `portal-publicapp.ut.edu.vn/api/v1/lichhoc/lichTuan`) trước bất kỳ log, cache, telemetry, crash report hoặc thao tác copy link nào.
   - Đồng thời cắt `sesskey=` và `token=` khỏi mọi log lỗi/exception của `client.py` (`client.py:1943,2085,2090`).
2. **Lỗi phụ #1 (`data_orchestrator.py:493,633`)**: Thay toàn bộ luồng lịch ICS/tháng THNN bằng `MoodleWebSyncAdapter` Tier-1 batched AJAX; đồng thời đặt `opener.addheaders = [("User-Agent", _DEFAULT_UA)]` làm phòng vệ chiều sâu trong `MoodleClient._ensure_html_opener` (`client.py:980`) và `login_session` (`:1855`).
3. **Lỗi phụ #2 (`src/notifiers/windows.py:596`)**: Kẹp thời gian chờ của `_schedule_condition.wait(timeout=...)` về `min(wait_seconds, min(3600.0, float(threading.TIMEOUT_MAX) / 2.0))`, ngăn `OverflowError` giết luồng `windows-reminder-scheduler` và tự phục hồi sau sleep/DST.

---

### 5.4 Nộp bài tập Native (`WebSubmissionGateway` + Streaming Upload) trên `Courses` & `THNN`

```mermaid
sequenceDiagram
    participant UI as DetailView / PaneAssignmentView
    participant WF as SubmissionWorkflow (per-origin-cmid Mutex)
    participant GW as WebSubmissionGateway
    participant M as Moodle 4.3 (courses) / 4.5 (thnn)

    UI->>WF: Mở bài tập (1 GET duy nhất từ fetch_full_details)
    WF->>GW: load_snapshot(cmid) [READ-ONLY]
    GW->>M: GET /mod/assign/view.php?id=cmid
    M-->>GW: HTML (.submissionstatustable, .full_assignsubmission_file_sid, action buttons)
    GW-->>UI: SubmissionSnapshot (has_timelimit_gate, team_submission, view_revision)

    Note over UI,WF: Người dùng chọn tệp & bấm "Tải lên & Nộp" (hoặc Xóa / Đổi tên)
    UI->>WF: mutate_files(FileMutationIntent, on_progress, cancel_event)
    WF->>GW: Verify view.php fingerprint + !has_timelimit_gate + !team_submission
    WF->>GW: open_edit_context(cmid)
    GW->>M: GET /mod/assign/view.php?id=cmid&action=editsubmission
    M-->>GW: form.mform (lastmodified, files_filemanager=itemid, onlinetext_editor[*]) + M.form_filemanager.init

    alt Có submissionstatement (drafts=0) & !accept_statement
        GW-->>UI: STATEMENT_NOT_ACCEPTED (partial=False, exact Moodle text) [0 byte uploaded]
        UI->>UI: Hiện Modal Cam kết -> gọi lại FileMutationIntent(accept_statement=True)
    end

    GW->>M: POST /repository/draftfiles_ajax.php?action=list (verify draft == snapshot)
    loop Từng tệp mới (64KB FD-pinned _MultipartStreamReader)
        GW->>M: POST /repository/repository_ajax.php?action=upload (Content-Length tường minh)
        GW-->>UI: Progress % + MB/s + nút Hủy
    end
    Note over GW,M: Xóa/Đổi tên chỉ gọi draftfiles_ajax (delete / deleteselected / mkdir / updatefile)
    GW->>M: POST /repository/draftfiles_ajax.php?action=list (Pre-POST exact byte assert)
    UI->>UI: Vô hiệu nút Hủy ("Đang xác nhận & lưu bài trên Moodle...")
    GW->>M: POST /mod/assign/view.php (action=savesubmission, lastmodified, onlinetext_editor[*]) [NO REDIRECT]
    M-->>GW: BẮT BUỘC HTTP 303 -> /mod/assign/view.php?id=cmid (HTTP 200 = REJECT!)

    opt submissiondrafts=1 & finalize=True
        GW->>M: GET /mod/assign/view.php?id=cmid&action=submit
        alt Có submissionstatement & !accept_statement
            GW-->>UI: STATEMENT_NOT_ACCEPTED (partial=True, draft snapshot)
            UI->>UI: Xóa ngay _selected_files -> Modal Cam kết -> FinalizeSubmissionIntent(accept_statement=True)
        else Hợp lệ
            GW->>M: POST /mod/assign/view.php (action=confirmsubmit, submissionstatement=1) [NO REDIRECT -> 303]
        end
    end

    GW->>M: GET /mod/assign/view.php?id=cmid (Post-POST verify exact files & status)
    GW-->>UI: SubmissionMutationResult -> ActivityStateBus.publish_activity_changed()
```

#### A. Snapshot Chỉ đọc & Khử Double-GET (`GET /mod/assign/view.php?id=<cmid>`)
1. **1 GET duy nhất khi mở bài**: `DataOrchestrator.fetch_full_details()` phân tích `GET /mod/assign/view.php?id=<cmid>` một lần tạo đồng thời `details` và `details["prefetched_snapshot"]` (`SubmissionSnapshot`). `DetailView.update_detail` nhận thẳng `prefetched_snapshot`, loại bỏ hoàn toàn GET thứ 2 từ `_async_load_submitted_files` và trạng thái treo `"Đang đồng bộ với Moodle..."`.
2. **Quy tắc phân tích DOM `view.php` (phạm vi `#region-main` & `.submissionstatustable`, loại trừ `.previousattempts`)**:
   - **6+ tệp & `onlinetext` `.hidefull` (Red-Team #4)**: Moodle ẩn danh sách 6..20 tệp bên trong `div.hidefull.full_assignsubmission_file_<sid>` (trong khi `.summary_*` chỉ ghi `"6 files"`!). Luôn ưu tiên đọc `.full_assignsubmission_file_<sid>` (fallback `.summary_assignsubmission_file_<sid>`) và **lọc cứng đường dẫn chứa `/assignsubmission_file/submission_files/`** để lấy đúng `(submission_id, filepath, name, url)` cùng thời gian `.fileuploadsubmissiontime`. Tương tự, đọc `online_text` từ `.full_assignsubmission_onlinetext_<sid>` (fallback `.summary_*`), không bao giờ đọc cả `<td>` (bị nhân đôi văn bản).
   - **Không có `td.submissionstatusnew`**: Moodle chỉ gắn `td.submissionstatussubmitted`, `td.submissionstatusdraft`, `td.submissionstatusreopened`, `td.submissiongraded`, `td.submissionnotgraded`, `td.submissionlocked`. Khi `.submissionstatustable` không có lớp `submissionstatus*` nào -> `raw_status = "new"` (`not_submitted`).
   - **Năng lực máy chủ (phi ngôn ngữ)**: Kiểm tra sự tồn tại của các form/nút `action=editsubmission` (`can_edit`), `action=submit` (`submission_drafts=True, can_submit=True`), `action=removesubmissionconfirm` (`can_remove`).
   - **Phát hiện Cổng Timed-Assignment không tác dụng phụ (Mục 5.8 #2)**: Các nút thường là `<form method="get">` (`input[name="action"]`), còn bài tập giới hạn thời gian **chưa bắt đầu** dựng thành **`<a href*="action=editsubmission" class="btn">`** (`action_link`).
     - Khi **`has_timelimit_gate = True`** (chưa bắt đầu tính giờ): **Chặn fail-closed, chỉ mở trên WebView** (tương tự `team_submission = True` — ẩn bộ chọn tệp native trong `SubmissionUiPolicy`, từ chối trong `SubmissionWorkflow` với `SubmissionErrorCode.UNSUPPORTED_OPERATION`, hiển thị CTA `"Bài tập có giới hạn thời gian làm bài — Mở trên WebView để bắt đầu tính giờ"`). Không xây dựng luồng tự khởi động đồng hồ ở Phase 1, tuyệt đối không gọi `GET editsubmission` (ngăn Moodle 4.3 `courses` đóng dấu `timestarted = time()` vĩnh viễn!).
     - Khi **`has_timelimit_gate = False`** trên bài tập giới hạn thời gian **đã bắt đầu** (`timestarted > 0`, máy chủ dựng `<form action="editsubmission">` bình thường): **Cho phép tải lên & chỉnh sửa native bình thường** (không có tác dụng phụ mở đồng hồ) và hiển thị nổi bật `.timeremaining` trên `DetailView`.
   - **Phát hiện Nộp bài nhóm (`team_submission=True`, Red-Team #2)**: Kiểm tra hàng `"Group"` / `"Nhóm"` trong `.submissionstatustable` (và kiểm tra lại trên `editsubmission`), gán `team_submission = True` để `submission_workflow.py:735` fail-closed bảo vệ tệp của đồng đội.
   - **Chữ ký `fingerprint` cho snapshot HTML**: Bổ sung `has_exact_file_sizes: bool = True` (HTML đặt `False`) và `view_revision: str = ""` (băm `sha256` của `(submission_id, last_modified_text, sorted((filepath, name, fileuploadsubmissiontime_text)))`) vào `SubmissionSnapshot.fingerprint` (`submission_models.py:114-147`) để phát hiện ghi đè cùng tên tệp ngay cả khi `view.php` không có `filesize`/`timemodified` nguyên.

#### B. Mở `editsubmission`, Trích `M.form_filemanager.init` & Bảo toàn `onlinetext`
1. **Khóa Mutex chia sẻ per-`(origin, cmid)` (Red-Team #4)**: Vì `DetailView` ở Dashboard và `PaneAssignmentView` ở Môn học khởi tạo 2 thực thể `SubmissionWorkflow` độc lập, đặt một bảng khóa `threading.Lock` theo `(origin, cmid)` trên `MoodleClient` (hoặc `SubmissionCoordinator`) để ngăn 2 tab cùng gửi đột biến song song. Truyền `get_account_epoch=self._resolve_account_epoch` và `on_open_external=self._launch_url_safe` vào `PaneAssignmentView` (`courses_coordinator.py:572-581`).
2. **Phân tích `GET /mod/assign/view.php?id=<cmid>&action=editsubmission`**:
   - Thu thập toàn bộ input trong `<form class="mform">` (`lastmodified`, `id`, `userid`, `action="savesubmission"`, `sesskey`, `_qf__mod_assign_submission_form="1"`, `mform_isexpanded_*`, `files_filemanager` = draft `itemid`, `submitbutton`, và `<input type="checkbox" name="submissionstatement">` nếu có).
   - **Bảo toàn `onlinetext` & Chặn plugin lạ (Red-Team #1)**: Nếu form chứa `onlinetext_editor[text]`, `onlinetext_editor[format]`, `onlinetext_editor[itemid]`, bắt buộc sao lưu nguyên trạng không cắt xén để gửi kèm trong `POST savesubmission`. Nếu form chứa input từ plugin nộp bài không hỗ trợ (ví dụ Turnitin / custom plugin ngoài `file`, `onlinetext`, `comments`) -> fail-closed ngay với `SubmissionErrorCode.UNSUPPORTED_OPERATION`.
   - **Trích JSON `M.form_filemanager.init(Y, {...})`**: Tìm vị trí `M.form_filemanager.init(Y,` và dùng **`json.JSONDecoder().raw_decode(html, idx)`** (không dùng regex), chọn đúng đối tượng có `int(obj["itemid"]) == int(form_inputs["files_filemanager"])`:
     - Ép kiểu tường minh `int(obj["maxbytes"])`, `int(obj["maxfiles"])`, `int(obj["areamaxbytes"])` (vì live `courses` trả `"104857600"` và `"6"` dạng `str`!).
     - Đọc danh sách đuôi tệp đã bung sẵn từ **`obj["filepicker"]["accepted_types"]`** (chuẩn hóa `"*"` -> `["*"]`), **KHÔNG đọc `obj["accepted_types"]`** (chứa tên nhóm thô như `"document"` sẽ làm hỏng `mimeinfo()` của `repository_upload`!).
     - Tìm động `upload_repo_id` từ `obj["filepicker"]["repositories"]` nơi `repo["type"] == "upload"` (live là `"5"`, tuyệt đối không hardcode).
     - Lấy `ctx_id = obj["context"]["id"]`, `client_id = obj["client_id"]`.
3. **Kiểm tra chéo & Cổng cam kết trước khi ghi 1 byte**:
   - Nếu `submissionstatement` checkbox hiện diện trên `editsubmission` (`submissiondrafts=0`) và `not intent.accept_statement` -> hủy ngay trước mọi lệnh upload/xóa, trả `STATEMENT_NOT_ACCEPTED` (`partial=False`) kèm đúng đoạn văn bản cam kết trích từ Moodle.
   - Gọi `POST /repository/draftfiles_ajax.php?action=list` (`itemid`, `sesskey`, `filepath="/"`, duyệt đệ quy `tree.children` chỉ khi không rỗng), xác nhận tập tệp trong draft khớp `view.php` (sai khác -> `STALE_SNAPSHOT`), sau đó chạy `validate_desired_files()` với giới hạn thật (`maxfiles`, `maxbytes`, `areamaxbytes`, `accepted_types`, `size > 0`).

#### C. `_MultipartStreamReader` Streaming 64 KB FD-Pinned & Các Thao tác `repository_ajax` / `draftfiles_ajax`
1. **Streaming Upload O(64 KB) RAM (`MoodleClient._post_session_multipart`, Red-Team #6)**:
   - Tại `detail_view.py:2054-2058`: đổi `FilePicker.pick_files(..., with_data=bool(platform_utils.IS_MOBILE or getattr(self._page, "web", False)))`. Mở rộng `SelectedSubmissionFile` (`submission_workflow.py:39-44`) chấp nhận `source_path: Path | None = None` (khi có đường dẫn đĩa Desktop không đọc tệp vào RAM).
   - `_MultipartStreamReader` mở `source_path` **đúng 1 lần** (`os.open` với `O_NOFOLLOW` trên POSIX + `os.fstat(fd)` xác minh `stat.S_ISREG(st.st_mode)` và `fstat_size > 0` vì Moodle từ chối tệp 0 byte / toàn NUL).
   - Đọc trực tiếp từ chính `fd` đó (0 TOCTOU theo đường dẫn); nếu tổng byte đọc thực tế `<` hoặc `>` `fstat_size` -> ném lỗi và đóng ngay socket (chống lệch `Content-Length`).
   - Chấp nhận `fields: Sequence[tuple[str, str]]` (gửi lặp `accepted_types[]`), cắt bỏ `\r\n\x00` và thoát `"` / `\` trong `name` & `filename`, tính chính xác `Content-Length` (`encode_chunked=False`, tương thích 100% Cloudflare & PHP `$_FILES`).
   - Trong `.read(size)` (khớp `blocksize=65536`): kiểm tra `cancel_event.is_set()` trước mỗi khối -> ném `UploadCancelledError` (`< 10ms` hủy, đóng ngay socket, không trả về pool Keep-Alive); tính EWMA `speed_bps` và bắn `on_progress(file_idx, total_files, sent_bytes, total_bytes, speed_bps)` điều tiết `>= 64 KB` hoặc `>= 50ms`.
   - Giao diện `DetailView`: Pha 1 hiện thanh tiến trình hữu hạn `"Đang tải tệp 1/2 · 64% (3.8 MB/s)..."` + nút **`"Hủy"`**; khi `sent == total` chuyển sang pha 2 pulse `"Đang xác nhận & lưu bài trên Moodle..."` và **vô hiệu hóa nút `"Hủy"`** trước khi gửi `POST savesubmission`/`confirmsubmit`/`removesubmission`.
2. **Hợp đồng chính xác `repository_ajax.php` & `draftfiles_ajax.php`** (tất cả đều gửi POST body không rỗng để tránh `errorpostmaxsize`):
   - `POST /repository/repository_ajax.php?action=upload`: file `repo_upload_file` + `action=upload`, `repo_id`, `itemid`, `ctx_id`, `sesskey`, `client_id`, `env=filemanager`, `maxbytes`, `areamaxbytes`, `savepath`, `title=""` (**bắt buộc để trống `title`** để Moodle giữ sạch tên tệp đuôi phức tạp như `.c++`), `author`, `license`, lặp `accepted_types[]`. Chỉ truyền `overwrite=1` khi là thao tác `REPLACE` tường minh; ở `ADD` nếu nhận `{"event": "fileexists", "newfile": ...}` -> **bắt buộc gọi `action=deletetmpfile`** (`newfilepath`, `newfilename`, `itemid`, `repo_id`, `sesskey`, `ctx_id`) rồi trả `DUPLICATE_FILENAME`.
   - `POST /repository/draftfiles_ajax.php?action=list`: dùng **`item["size"]` (`int | None`)**, **KHÔNG ép kiểu `item["filesize"]`** (chuỗi định dạng `"1.2 MB"`!), dùng `datemodified`/`datecreated`, và nhận diện tệp bằng **`item["type"] != "folder"`** (vì mọi file nén `.zip`/`.rar`/`.7z`/`.tar`/`.gz` có `type == "zip"`!).
   - `action=delete` (`itemid`, `filepath`, `filename`, `sesskey`) — xóa thư mục với `filename="."` sẽ xóa đệ quy cả cây con; `action=deleteselected` (`selected=json([{"filename", "filepath"}])`) xóa hàng loạt trong 1 POST (tối ưu cho `REPLACE` / xóa nhiều tệp); `action=mkdir` (`filepath`, `newdirname`); `action=updatefile` (`filepath`, `filename`, tùy chọn `newfilename`, `newfilepath`; bỏ `newauthor`/`newlicense` giữ nguyên siêu dữ liệu cũ!).
   - **Bẫy xóa tệp cuối cùng (`submission_workflow.py:433-440`)**: Cả `MutationOperation.CLEAR` **lẫn** `MutationOperation.REMOVE` khi `not plan and not snapshot.online_text.strip()` PHẢI định tuyến sang `_remove_submission_verify()` (`action=removesubmission`, fail-closed nếu `not can_remove`), vì `assign::save_submission()` từ chối lưu bài rỗng (`submissionempty`).

#### D. Bắt buộc Kiểm tra HTTP `303`, Quy trình 2 Pha `STATEMENT_NOT_ACCEPTED` & Gỡ rào THNN
1. **Chống nuốt lỗi HTTP 200 (Red-Team #3)**:
   - Thêm phương thức `MoodleClient.post_session_form_no_redirect()` (dùng opener không tự follow redirect hoặc ghi nhận hop redirect cục bộ theo luồng).
   - Cả 3 lệnh đột biến **`savesubmission`**, **`confirmsubmit`** (chú ý: action chuẩn trong `submissionconfirmform.php:49-65` là `action=confirmsubmit` + `_qf__mod_assign_confirm_submission_form=1`, KHÔNG phải `submitforgrading`!), và **`removesubmission`** BẮT BUỘC kiểm tra nhận được **HTTP `303` (hoặc `302`) trỏ về `/mod/assign/view.php?id=<cmid>`** (không chứa `action=editsubmission|submit|removesubmissionconfirm`).
   - Mọi phản hồi HTTP 200 dựng lại form (`#mform1`, `.invalid-feedback`, `.alert-danger`, `#id_error_*`) bị từ chối ngay (`submissionmodified`/`submissionmodifiedgroup` -> `STALE_SNAPSHOT`). Sửa `client.py:3282` (đang trả mù `True`). Không bao giờ tự retry khi rớt mạng giữa POST đột biến — đối chiếu lại qua `GET view.php`.
   - **Xác minh 2 lớp**: (1) Trước `POST savesubmission`, gọi `draftfiles_ajax.php?action=list` xác minh khớp tuyệt đối `(filepath, name, size)` + `filecount`; (2) Sau `303`, gọi `GET view.php` xác minh khớp `(filepath, name)` (từ `.full_assignsubmission_file_<sid>`) và `raw_status`.
2. **Máy trạng thái Bản nháp (`submissiondrafts=1`) & Cam kết 2 Pha `partial=True` (Red-Team #5)**:
   - Khi `snapshot.submission_drafts and snapshot.raw_status == "draft"`: hiển thị banner vàng cố định `_draft_warning_banner` (`C.WARNING`): *"Bài đang ở trạng thái BẢN NHÁP — Giảng viên chưa thể chấm cho đến khi bạn bấm 'Nộp chính thức để chấm điểm'."* Tô màu trạng thái `MutationOutcome.DRAFT_SAVED` bằng `C.WARNING` (tuyệt đối không dùng `C.SAFE`).
   - Khi `submissiondrafts=1` và `_selected_files` không rỗng: nút chính = **`"Tải lên & Nộp chính thức"`** (`mutate_files(..., finalize=True)` kèm Modal xác nhận không thể chỉnh sửa sau khi nộp), nút phụ = **`"Chỉ lưu bản nháp"`** (`finalize=False`), **ẨN** nút `_finalize_btn` độc lập (khắc phục lỗi người dùng bấm "Nộp bài" bỏ quên tệp mới chọn tại `detail_view.py:2361-2385`!).
   - **Xử lý `STATEMENT_NOT_ACCEPTED` khi `partial=True`**: Nếu `submissiondrafts=1` và bản nháp đã được lưu thành công nhưng bước `GET action=submit` dừng lại vì thiếu cam kết (`result.partial == True`), `DetailView` **PHẢI xóa ngay `_selected_files`** và cấu hình Modal cam kết gửi **`finalize_submission(FinalizeSubmissionIntent(accept_statement=True, expected_fingerprint=result.snapshot.fingerprint))`** (chỉ gửi lại `FileMutationIntent` ban đầu khi `result.partial == False`, tức `submissiondrafts=0`!).
3. **Gỡ toàn bộ rào cản THNN & Sửa bảng tệp đã nộp**:
   - Xóa khối chặn `site_identity == "thnn"` tại `src/gui/components/detail_view.py:1383-1391`.
   - Sửa `detail_view.py:489-501` (`_client_matches_native_submission_site`) sang `client.can_access_web_session()`.
   - Sửa `app_controller.py:3690-3703` định tuyến `get_client` động theo site của item (`thnn` -> `orchestrator.thnn_client`, `courses` -> `orchestrator.client`).
   - Sửa `app_controller.py:2258-2278` (`_submission_workflow_factory`) chấp nhận cả 2 client tin cậy và tiêm `WebSubmissionGateway(client)` khi `ws_gate` là `OPEN_DISABLED`.
   - Sửa copy cũ tại `detail_view.py:827-830,2175-2178` thành *"Chỉ tải lên file mới; file đã nộp trước đó được giữ nguyên trên Moodle."*
   - Sửa `src/gui/components/detail/submitted_files_table.py:20-44`: hiển thị `"—"` khi `size <= 0`, ẩn `"Ngày tạo"` khi `timecreated <= 0`, và thêm nút **Xem / Tải xuống** từng tệp đi qua `client.download_session_file()`.

---

### 5.5 Làm bài & Xem lại Quiz Thống nhất Dual 4.3 / 4.5

1. **Bộ phân tích dùng chung `src/core/moodle/quiz_overview_parser.py` (`parse_quiz_overview_html(html, base_url)`)**:
   - Dùng chung cho `CourseActivityService.fetch_quiz_activity()`, `DataOrchestrator.fetch_full_details()`, `_fetch_one_activity_status()`, Tier-2 fallback THNN, và `_on_quiz_player_closed()`.
   - Phạm vi truy vấn: `root = soup.select_one("#region-main") or soup`.
   - **Nhánh 1 — Moodle 4.5 `mod_quiz/list_of_attempts` (`thnn.ut.edu.vn`)**:
     - Quét `root.select("div.card")` chứa `table.quizreviewsummary`.
     - Lấy số lượt từ `h4.card-title` (regex `\d+`), các cặp khóa-giá trị từ `table.quizreviewsummary tbody tr` (`th`/`td`), và link xem lại từ `.card-body a[href*='review.php']` hoặc `.card-body form[action*='review.php']`.
     - **Sắp xếp lại danh sách lượt thi theo `attempt_number` tăng dần** (vì `m405/mod/quiz/view.php:113` chạy `array_reverse()` đẩy lượt mới nhất lên đầu!).
     - Xử lý bài nhiều hạng mục điểm (`marks<id>` trong `attempt_summary_information.php:312-327`): lấy dòng điểm quy đổi cuối cùng (chứa thang điểm/`%`) làm `grade`.
   - **Nhánh 2 — Moodle 4.3 `table.quizattemptsummary` (`courses.ut.edu.vn`)**:
     - Ánh xạ cột động theo `<thead> th` (chấp nhận cả `en` lẫn `vi` live: **`"Làm lại"`** / `"Attempt"` / `"Lần thử"`, `"Trạng thái"` / `"State"` / `"Status"`, `"Điểm"` / `"Marks"` / `"Grade"`, `"Xem lại"` / `"Review"`).
     - Chịu được việc Moodle bỏ hoàn toàn cột Attempt khi `max_attempts == 1` (4 cột -> `Trạng thái` dịch sang `c0`!).
     - **Trích URL xem lại từ CẢ `<a>` LẪN `<form>` (Live Catch quan trọng nhất trên `courses` 4.3!)**: Trên `courses.ut.edu.vn`, nút xem lại là `<form method="post" action=".../mod/quiz/review.php">` với `<input name="attempt">` và `<input name="cmid">` (**0 thẻ `<a>`!**). Bộ phân tích phải kiểm cả `a[href*='review.php']` lẫn `form[action*='review.php']`, chuẩn hóa thành URL `GET /mod/quiz/review.php?attempt=<id>&cmid=<cmid>&showall=1`. Khi thấy `.noreviewmessage` hoặc không có cả 2 -> gán `review_permitted = False`, `review_url = ""`.
   - **Chuẩn hóa trạng thái song ngữ hỗn hợp (`vi` + `en` trên cùng trang)**:
     - Bóc `<span class="statedetails">` để lấy `time_submitted`, sau đó ánh xạ phần trạng thái chính về chuẩn:
       - `finished`: `'finished'`, `'đã xong'`, `'đã hoàn thành'`
       - `in_progress`: `'in progress'`, `'đang hoàn thiện'`, `'đang làm'`
       - `overdue`: `'overdue'`, `'quá hạn'`
       - `abandoned`: `'never submitted'`, `'không bao giờ được nộp'`, `'đã hủy'`
     - Hỗ trợ khóa thời gian/trạng thái cả 4.3 lẫn 4.5 (`Time taken`/`Duration`/`Thời gian thực hiện`, `State`/`Status`/`Trạng thái`, `Started on`/`Started`/`Bắt đầu vào lúc`, `Completed on`/`Completed`/`Kết thúc lúc`), xử lý 2 dòng trùng nhãn `"Điểm"` theo thứ tự (`marks` trước `grade`), và chuyển `,` -> `.` cho điểm số THNN `vi_VN`.
   - **Siêu dữ liệu `.quizinfo` + `.activity-dates` + `#intro`**: Trích `time_open`, `time_close`, `time_limit`, `max_attempts`, `grade_method`, `prevent_messages`, và phát hiện **SEB (`quizaccess_seb` / `safe exam browser` / `seb://`) + Password** ngay cả khi đã hết lượt làm bài (không có JS preflight) để cảnh báo rõ ràng cho sinh viên.
2. **Nâng cấp `parse_quiz_review_html_page` (`src/core/courses/activity_service.py:927-979, 1796-1833`)**:
   - Dùng trực tiếp `attempt.review_url` (giữ `&cmid=...` và gắn `&showall=1`), truyền đúng `attempt_number` và `state_label` thật thay vì hardcode `1` / `"Đã hoàn thành"` (`:969-970`).
   - Hỗ trợ đầy đủ nhãn 4.5 (`'duration'`, `'status'`, `'completed'`, `'không trả lời'`, `'hoàn thành'`), ưu tiên CSS class trên `div.que` (`correct`/`partiallycorrect`/`incorrect`/`notanswered`/`complete`).
   - Phát hiện `<audio><source>`, `<img>`, Cloze (`multianswer`), và MathJax trong câu hỏi (nhất là bài thi nghe tiếng Anh trên THNN có 2 track `<audio>`) để bật gợi ý/nút mở bản gốc trên WebView.
   - Xử lý gọn trường hợp máy chủ trả `"Review not permitted"` / `"Không được phép"` hoặc redirect về `view.php`.
3. **Nâng cấp `src/core/quiz_entry.py` & `QuizPlayerView`**:
   - Bổ sung cụm tiếng Việt live vào `_wrong_password()` (`:367-384`), `_page_reason()` (`:222-247`), và `_label_mode()` (`:186-219`): **`'mật khẩu chưa đúng'`**, **`'không cho phép nhiều lần thử'`**, **`'bài trắc nghiệm kết thúc'`**, `'thực hiện bài trắc nghiệm'`, `'làm lại bài trắc nghiệm'`, `'tiếp tục lần làm bài'`.
   - Mở rộng `_OverviewParser` (`:104-115`) thu thập `<input type="checkbox">` (hỗ trợ `quizaccess_honestycheck` trên `QuizPlayerView._show_entry_prompt` tại `quiz_player_view.py:676-743`) và fail-closed sạch sẽ nếu gặp input bắt buộc lạ không phải password/checkbox.
   - Khi `POST /mod/quiz/startattempt.php` trả HTTP 200 HTML thay vì `303` -> phân tích `.invalid-feedback` / `.error` bên trong `#mod_quiz_preflight_form` (không chỉ kiểm tra `_wrong_password`), tuyệt đối không tự retry mà đối chiếu qua `GET view.php`.
4. **Sửa định tuyến & Làm mới 1-GET sau khi đóng Quiz**:
   - Sửa `_guarded_open_quiz_activity` (`src/gui/app_controller.py:3662-3679`): kiểm `target.url` (tham số 0 là `QuizLaunchTarget`) hoặc `q_args[0]` (`activity: dict`) để nhận đúng `site_kind` (`"thnn"` vs `"courses"`).
   - Sửa `_on_quiz_player_closed` (`app_controller.py:6913-7011`): chỉ gọi **ĐÚNG 1 GET** `/mod/quiz/view.php?id=<cmid>` qua `parse_quiz_overview_html()`, đẩy thẳng `QuizActivitySummary` vào `QuizActivityView.apply_summary(summary)` (**xóa bỏ `overlay.reload()` tại `:7010` gây GET trùng lặp!**), cập nhật `DetailView` và phát `ActivityStateBus.publish_activity_changed(...)` (làm mới luôn cache `Điểm môn` nếu có điểm MCQ mới).
   - Cập nhật `QuizActivityView` (`activity_views.py:1789-1855`): dùng `normalize_submission_status(attempt.state)` thay tập chuỗi cứng, và vô hiệu hóa / đổi nhãn `"Chưa cho phép xem lại"` khi `not att.review_url`.
   - Thêm nút native **`"Xem lại bài làm"`** ngay trên Dashboard `DetailView` (`detail_view.py:1474-1533`) khi `review_permitted == True` trên **CẢ 2 site** `Courses` & `THNN`.

---

### 5.6 `ActivityStateBus`, Offload UI 0ms, `DemoSandbox` Parity & Mobile Stage A

#### A. `ActivityStateBus` (`src/gui/controllers/state_sync_bus.py`) & Làm ấm Cache 2 chiều
1. **`publish_activity_changed(site_identity, cmid, course_id, url, status, details_patch, account_epoch)`**:
   - Xác thực `account_epoch == current_epoch` (và `cache.generation` khi chạm `CourseCacheStore` — Red-Team #13).
   - **Luôn** gọi `orchestrator.invalidate_detail_cache(url)` kể cả khi mục đó không nằm trong `self.all_data` (khắc phục lỗi tại `app_controller.py:8430`), tùy chọn gieo sẵn `SubmissionSnapshot`/`QuizActivitySummary` TTL 15s.
   - **Tổng quan (`Dashboard`)**: cập nhật `self.all_data` cho **MỌI trạng thái chuẩn** (`submitted`, `graded`, `draft`, `in_progress`, `not_submitted` — sửa cổng chỉ nhận `COMPLETED` tại `app_controller.py:8517-8528`), ghi `_pending_updates[url]` (chống poll đang bay ghi đè ngược), cập nhật footer, lưu `data_cache.save_local_activities` qua `asyncio.to_thread`, và điều chỉnh báo thức (hủy ngay khi `submitted`/`graded`, đặt lại khi xóa bài về `not_submitted`/`draft`).
   - **Lịch (`Calendar`)**: nếu đang hiển thị -> gọi `calendar_view.patch_activity_status(url, status)` giữ nguyên vị trí cuộn; nếu đang ẩn -> đánh dấu `_calendar_dirty = True` để lần mở tới vẽ lại ở 0ms.
   - **Môn học (`Courses`)**: đẩy nền `CourseCatalogService.patch_module_completion_local(source, course_id, cmid, completed=(status in COMPLETED))` -> cập nhật nguyên tử `course_tree_<source>_<cid>` + tính lại `CourseSummary.completed_count`/`progress`; nếu đang mở đúng môn đó -> vá trực tiếp `CourseDetailPane` & `CourseListPane`.
   - **Bảng điểm / Điểm môn**: khi trạng thái chuyển `graded` (hoặc quiz trả điểm mới) -> vô hiệu độ tươi cache điểm của `(source, course_id)` và làm mới nếu subtab `Điểm môn` đang mở.
2. **Làm ấm Cache chéo 2 chiều (0ms chuyển tab, 0 RPC trùng lặp)**:
   - **Dashboard -> Courses**: Đẩy thẳng danh sách khóa từ Tier-1 `allincludinghidden` vào `CourseCatalogService.ingest_catalog_from_sync(source, summaries, synced_at)` (bảo toàn pin/unseen/cờ Portal và kiểm `cache.generation`).
   - **Courses -> Dashboard**: Tổng quát hóa `apply_cached_thnn_completions` (`refresh_coordinator.py:190-204`, `app_controller.py:6320-6336`) thành `apply_cached_course_completions` cho **cả `"courses"` và `"thnn"`**.
   - **Cache Điểm thống nhất**: Một `SingleFlight` gradebook parser + `CourseCacheStore` dùng chung cho `CourseCatalogService.load_course_grades`, `GradeOverviewView` 2-tab popup (`app_controller.py:5631-5770`), và `CourseGradeMonitor`.

#### B. 6 Điểm Offload Main-Thread Flet (0ms UI Blocking) + SWR/Skeleton + Copy `late_allowed`
| Vị trí (`file:line`) | Tác vụ chặn UI hiện tại | Giải pháp Offload 0ms |
|---|---|---|
| `courses_state.py:149-186,252-260`, `course_detail_pane.py:728`, `courses_tab_view.py:1154` | `is_empty_spacer_label()` và `_label_inline_card()` chạy `BeautifulSoup` **2 lần/module đồng bộ trên UI thread** mỗi lần render/filter. | Gắn `@functools.lru_cache(maxsize=512)` lên `extract_readable_html_and_links` và pre-warm toàn bộ HTML section ngoài UI thread trong `open_course_cached` / `sync_course_delta`. |
| `detail_view.py:1739-1740`, `gui/core/utils.py:833-839,871-949` | `html_to_markdown()` chạy đồng bộ trên UI thread và gọi nhiều syscall `os.lstat()` + `Path.resolve()` cho từng `<img>`. | Tính trước `details["description_markdown"] = html_to_markdown(cached_html)` ngay trong worker `asyncio.to_thread` sau `pre_cache_description_images` (`app_controller.py:8656`, `courses_coordinator.py:624`). |
| `courses_coordinator.py:1117-1135` | `open_attachment_bytes_in_overlay` gọi `catalog_service.record_recent()` (lock tệp + JSON + `os.replace`) đồng bộ giữa animation. | Chuyển sang `self._schedule(self._record_recent_async, entry)` -> `asyncio.to_thread`. |
| `courses_tab_view.py:716` -> `catalog_service.py:422` | Property `has_portal_current_term` gọi `load_catalog()` đồng bộ trên UI thread. | Trả `has_portal` cùng tuple từ `load_cached_catalog` chạy nền (`:704`). |
| `app_controller.py:5600,5646,5652` | Đọc tệp JSON cache điểm đồng bộ khi bấm mở popup `Bảng điểm`. | Thêm `peek_cached_*()` chỉ đọc RAM trên `CourseCacheStore`; mọi đọc đĩa/mạng đi qua `_fetch_moodle_course_grades_async` (`asyncio.to_thread`). |
| `app_controller.py:6410-6416` | Ghi `save_server_snapshot` xong lập tức đọc & parse lại cả tệp JSON chỉ để lấy `last_successful_sync_at`. | Cho `save_server_snapshot` trả trực tiếp `saved_at`. |

- **Skeleton & SWR**: Dùng `build_assignment_loading_skeleton` cho `DetailView` khi tải lạnh và hairline progress 2px trên nội dung cache khi SWR; giữ nguyên bảng điểm cache trong `CoursesTabView` (`:943-976`) khi làm mới `Điểm môn`; gỡ `if course.source != "courses": return` tại `courses_coordinator.py:947` để prefetch tệp `/pluginfile.php` cho cả THNN.
- **Chuẩn hóa hiển thị `late_status == "late_allowed"` khi `cutoff_date == 0`** (không có WS `cutoffdate`):
  - `gui/core/utils.py:242-245`: trả `("Cho phép nộp muộn", False, C.WARNING, None)` (thay `"Còn nộp muộn"` & `0.0` gây thanh tiến độ rỗng lỗi).
  - `activity_card.py:287,306-355`: ẩn thanh `_progress_ctrl` khi `progress_val is None`, hiển thị nhãn màu hổ phách `"Vẫn cho nộp muộn"`.
  - `detail_view.py:995-1012,1192-1225,1294-1302,1546-1559`: đổi `_countdown_label = "Trạng thái hạn"`, `_countdown_txt = f"Quá hạn {elapsed_short} · Vẫn cho nộp muộn"`, hiện `_cutoff_row` với `"Đang mở (Moodle không hiển thị giờ đóng)"`.
  - `calendar_view.py:2626` (`_make_mini_card`): chuyển từ `get_countdown()` sang `get_card_countdown(act)` để không báo đỏ `"Quá hạn"` sai trên Lịch.

#### C. `DemoSandbox` Parity 4.3 / 4.5 (CH Play & MS Store Review Gate)
- `MoodleClient.call_ajax_batch()` bắt buộc chặn sớm `if self._is_demo_mode():` (giống `call_ajax_api` tại `client.py:1960-1969`), thực thi hoàn toàn offline với 0 socket.
- Mở rộng `src/core/demo/moodle_router.py:432-474` (`handle_ajax_call`) nhận biết theo cả `COURSES_ORIGIN` và `THNN_ORIGIN` cho: `core_session_time_remaining`, `core_course_get_enrolled_courses_by_timeline_classification`, `core_courseformat_get_state` (`101/102/103` + `201`), `core_calendar_get_action_events_by_timesort`, `core_calendar_get_calendar_monthly_view`, `core_course_get_updates_since`, `message_popup_get_popup_notifications`, `mod_forum_get_discussion_posts`.
- Mở rộng `src/core/demo/moodle_html.py:124-259` (`render_session_html`) dựng DOM thực tế 4.3 & 4.5 (không dùng `td.submissionstatusnew` cho bài chưa nộp; `table#overview-grade` dùng `/course/user.php?mode=grade&id=<cid>&user=<uid>` kèm `tr.emptyrow`; THNN `2002` dựng 4.5 `list_of_attempts` cards theo thứ tự **mới nhất trước**; đầy đủ `/course/view.php`, `/mod/assign/{index,view}.php`, `/mod/quiz/{index,view,review}.php`, `/mod/resource/view.php?forceview=1`, `/mod/page/view.php`, `/mod/forum/view.php`, `/grade/report/user/index.php`).
- Mọi hàm ghi mới (`_post_session_multipart`, `draftfiles_ajax` ghi, `post_session_form_no_redirect`) đều fail-closed offline trong Demo Mode (`SubmissionErrorCode.DEMO_READ_ONLY`).

#### D. Mobile Stage A (`extensions/flet_uth_background_sync/` & `src/platform_utils/background_sync.py`)
1. **`src/platform_utils/background_sync.py:163-176` (`AndroidBackgroundBridge.configure`)**:
   - Khi `MOODLE_WS_TOKEN == ""` (WS tắt): **KHÔNG gọi `await self.service.logout()`!**
   - Thay bằng phương thức mới **`clear_ws_credentials()`** + `worker_mode="foreground_snapshot"`: chỉ xóa WS token trong `CredentialVault` và hủy công việc định kỳ WS `WorkManager` trên Android, **bảo toàn nguyên vẹn Room DB, toàn bộ báo thức `AlarmManager` (Android) và `receiptsKey` + `UNCalendarNotificationTrigger` (iOS)** do `import_activities(data_copy, authoritative=True)` nạp từ foreground sync.
2. **Android `MoodleWsClient.kt:264-303` & `MoodleSyncWorker.kt:120-128`**:
   - Trước khi `JSONObject(text)` (`:296`), kiểm tra HTTP 403 / `Content-Type` không phải JSON / thân JSON có `errorcode == "enablewsdescription"` hoặc `"servicenotavailable"` -> ném ngoại lệ **non-retryable** để `MoodleSyncWorker` trả `Result.failure()` (hoặc dừng chu kỳ) thay vì `Result.retry()` lặp vô hạn gây hao pin.
3. **Nền tảng tương lai**: Khi UTH mở lại WS, `WsCapabilityGate` + `set_credentials()` tự kích hoạt lại Kotlin WS worker mà không cần sửa code; khi chuyển sang **ADR 0006 Phase 4**, Rust `uthelper-core` qua `UniFFI` sẽ cung cấp headless non-WS background sync thống nhất mà không nhân đôi code Kotlin.

---

### 5.7 Bảng kiểm 13 Bất biến An toàn Red-Team Bắt buộc & 4 Lát cắt Thực thi

#### A. 13 Bất biến An toàn Red-Team (Bắt buộc có unit/integration test khóa hồi quy trước khi merge)

| # | Trụ cột | Bất biến bắt buộc | Điểm kiểm chứng cụ thể |
|---|---|---|---|
| **1** | Dữ liệu Nộp bài | Giữ nguyên vẹn `onlinetext_editor[text\|format\|itemid]` từ `editsubmission`; fail-closed `UNSUPPORTED_OPERATION` nếu gặp plugin lạ. | Unit test bài tập lai file+onlinetext + plugin Turnitin lạ. |
| **2** | Dữ liệu Nộp bài | Phát hiện `team_submission=True` từ `.submissionstatustable` (`Group`/`Nhóm`) + `editsubmission` -> chặn ghi trên cả `courses` & `thnn`. | Unit test HTML nhóm 4.3 VI + 4.5 EN (`cmid=447463`, `164518`). |
| **3** | Dữ liệu Nộp bài | `savesubmission`, `confirmsubmit`, `removesubmission` bắt buộc kiểm tra HTTP `303` -> `view.php`; từ chối mọi HTTP 200 form re-render (`submissionmodified` -> `STALE_SNAPSHOT`); xóa `isolated_jar` login thứ 2 tại `client.py:3206`. | Unit test fake HTTP 200 `#mform1` & `.invalid-feedback` + đếm số lần `POST /login/index.php == 0`. |
| **4** | Dữ liệu Nộp bài | Mutex chia sẻ per-`(origin, cmid)` giữa Dashboard & Courses; gắn `get_account_epoch` vào `PaneAssignmentView`; xác minh pre-POST `draftfiles list` + post-POST `.full_assignsubmission_file_<sid>` (6+ tệp); định tuyến xóa tệp cuối sang `removesubmission`; phát hiện `has_timelimit_gate` trước `editsubmission`; gọi `deletetmpfile` khi `fileexists`. | Test đồng thời 2 tab, test 6–10 tệp `.hidefull`, test timed assignment 4.3/4.5, test `fileexists` + last-file `REMOVE`. |
| **5** | Dữ liệu Nộp bài | Khi `STATEMENT_NOT_ACCEPTED` trả `partial=True` (`submissiondrafts=1` đã lưu nháp), xóa ngay `_selected_files` và cho modal gửi `FinalizeSubmissionIntent(accept_statement=True)`; chỉ gửi lại `FileMutationIntent` khi `partial=False`. | Test 2 kịch bản `drafts=0` (`partial=False`) & `drafts=1` (`partial=True`). |
| **6** | Dữ liệu Nộp bài | `_MultipartStreamReader` mở `source_path` 1 lần (`O_NOFOLLOW` + `fstat` `S_ISREG` + `size > 0`), hủy & đóng socket nếu đọc sai kích thước, thoát `\r\n\x00`/`"`/`\`, kích hoạt `cancel_event` khi đăng xuất/đổi tài khoản, không retry stream đã đọc. | Test truncation/growth giữa chừng, test hủy giữa chừng xác nhận socket đóng không trả pool. |
| **7** | Keep-Alive | Gọi `conn.timeout = timeout; conn.sock.settimeout(timeout)` trên mọi lần mượn socket (hủy socket nếu `OSError`). | Test mượn socket 2.5s cho request 60s xác nhận `settimeout(60)`. |
| **8** | Keep-Alive | Vét EOF chunked+gzip (`response.read(1) == b""`) tại `client.py:435-436`; thực thi đủ 7 điều kiện `_can_reuse()`; dùng `selectors.DefaultSelector()` thay `select.select()`. | Test HTTP 200 chunked+gzip reuse, HTTP 400/500 & exception đóng socket, test mock FD > 1024. |
| **9** | Keep-Alive | Chỉ auto-retry `RemoteDisconnected`/`ConnectionResetError`/`BrokenPipeError` (tuyệt đối KHÔNG `TimeoutError`!) trên `GET`/`HEAD` hoặc batch 100% thuộc `IDEMPOTENT_READ_AJAX_METHODS`; tách handler tạm cho `persist=False` / quiz client đóng trong `finally:`. | Test xác nhận `TimeoutError` và mọi POST đột biến không retry. |
| **10** | AJAX Batch | Không xếp RPC tùy chọn trước RPC lõi; kiểm `len(resp) == len(reqs)` và replay phần bị Moodle `break;` cắt cụt. | Test mock response cắt cụt ở index `k` xác nhận replay `k+1..N-1`. |
| **11** | Bảo mật & Wipe | `config.update_moodle_session` khóa `_settings_io_lock -> _settings_save_lock`, trần `<= 2048 B` UTF-16LE, `_NEVER_PLAINTEXT_SECRET_ATTRS = {"MOODLE_SESSION"}` (save & load), rollback toàn bộ `_SECRET_FIELDS` nếu `_credential_epoch` đổi giữa I/O. | Test race đổi mật khẩu / logout giữa `backend.write_all()` + test trần 2048 B + test không ghi JSON. |
| **12** | Bảo mật & PII | `ClassSession.link`/`meeting_url` `repr=False` + cắt `?token=<JWT>`; cắt `sesskey=`/`token=` khỏi log lỗi `client.py`; cấm `core_course_get_enrolled_users_by_cmid`; chuẩn hóa `/pluginfile.php` + chặn `text/html` tải nhị phân; không prefetch `resource`/`url` `view.php`. | Test `repr(ClassSession)` & log sanitizer không chứa JWT/`sesskey`/`token`. |
| **13** | Bảo mật & Wipe | Xóa sạch hoàn toàn khi logout/đổi tài khoản: RAM (`_session_owner != new_username`) + `config.clear_persisted_secrets()` + `ka_handler.reset_pool()` + `force=True` cho WebView2 & Mobile `CookieManager` (kể cả `UthAppWebView`) + kiểm `account_epoch`/`cache.generation` trên `ActivityStateBus` + Mobile Stage A `clear_ws_credentials()`. | Test chuyển đổi tài khoản A -> B xác nhận 0 rò rỉ cookie/cache/pool; test Mobile Stage A giữ alarms khi mất WS token nhưng xóa sạch khi logout thật. |

#### B. Lộ trình 4 Lát cắt Thực thi (4 Vertical Execution Slices)

| Slice | Phạm vi cốt lõi | Điều kiện nghiệm thu (Gate) |
|---|---|---|
| **Slice 1: Core Recovery & Speed** | `src/core/moodle/{ports,capability_gate,keepalive_handler,session_store,web_sync_adapter}.py`, `config.update_moodle_session` + `_credential_epoch`, `MoodleClient.login()` + `can_access_web_session()` + tách `can_fetch_activity_detail()`/`should_background_prefetch_details()` (tắt background HTML detail prefetch khi Non-WS) + SingleFlight + `QuizSessionLease`/`InteractiveWebSessionLease` + `sessionipnomatch2`, `maintenance.py` + non-recursive root probe, Tier-1 gzip batch (`month_-1` cho cả `timesort` & `monthly_view`) + Tier-2 delta & giới hạn phạm vi `quiz/view.php` (`Courses`+`THNN`), `/pluginfile.php` & `?forceview=1` 7-selector + ảnh mô tả, Mobile Stage A (`background_sync.py` + `MoodleWsClient.kt`), 2 lỗi phụ (`windows.py:596`, THNN UA). | `pytest` Slice 1 + `test_architecture_boundaries.py` + `test_uth_maintenance.py` xanh; live 50-req Cloudflare soak test (`0` 403s); warm steady-state sync `< 1.5s`; 0 background `/mod/*/view.php` GET sau sync Non-WS. |
| **Slice 2: Native Submission (`Courses` & `THNN`)** | `src/core/moodle/submission_web_gateway.py` + `_MultipartStreamReader`, cập nhật `SubmissionWorkflow` + `SubmissionSnapshot` (WebView-only fail-closed khi `has_timelimit_gate=True`, cho phép native + hiện `.timeremaining` khi `has_timelimit_gate=False`), gỡ rào THNN & nối dynamic `get_client` trong `DetailView`/`AppController`/`CoursesCoordinator`, banner bản nháp + 2-phase `STATEMENT_NOT_ACCEPTED` (`partial=True`), `submitted_files_table.py`, toàn bộ Red-Team Pillar 1 (#1–#6). | Toàn bộ `tests/test_submission_*.py` + test mới cho 6+ files `.hidefull`, `onlinetext`, `team_submission`, `has_timelimit_gate` (chưa bắt đầu vs đã bắt đầu), 303-check, streaming cancel, `partial=True` xanh. |
| **Slice 3: Dual 4.3/4.5 Quiz, Courses & Gradebooks** | `src/core/moodle/{quiz_overview_parser,web_course_provider}.py`, cập nhật `CourseActivityService` (`quiz_overview`, `quiz_review` `<audio>`/`<img>`, `mod_choice`, `mod_attendance&view=5`, `mod_forum` AJAX), `quiz_entry.py` (VI + checkbox preflight), `_guarded_open_quiz_activity` + 1-GET post-close + `DetailView` `"Xem lại bài làm"`, `mod_subsection` + `coursedisplay=1` + `&amp;` + `_WEBVIEW_ACTIVITY_MODS`, `shortname_parser`/`catalog_service` `HKIII` THNN join, hợp nhất `table.user-grade` & `table#overview-grade` + Dual-Site `GradeMonitor` (`"{site_id}:{course_id}"` + migration key cũ không bắn thông báo giả), cắt JWT `today_schedule.py`. | Test DOM 4.3 (courses) + 4.5 (thnn) + mixed VI/EN + `coursedisplay=1` + `mod_subsection` + gradebook + Dual-Site `GradeMonitor` migration + `HKIII` Portal join xanh. |
| **Slice 4: 0ms UX Smoothness, `ActivityStateBus`, `DemoSandbox` & Verification Gate** | `src/gui/controllers/state_sync_bus.py` + làm ấm cache 2 chiều, 6 điểm offload main-thread Flet, Skeleton/SWR + copy `late_allowed`, `DemoSandbox` 4.3/4.5 parity (`moodle_router.py`, `moodle_html.py`), complete logout/account-switch wipe (`force=True` WebView2/Mobile), cập nhật ADR + `docs/architecture/refactoring-log.md`. | Full `python -m pytest tests -q --tb=short` + `ruff check src tests` + `test_architecture_boundaries.py` + `test_demo_*.py` + smoke UI Flet desktop xanh 100%. |

---

### 5.8 Các Quyết Định Kỹ Thuật Đã Chốt Qua Builder Check

Bốn điểm biên sau đã được khóa tường minh để loại trừ mọi cách hiểu khác nhau trong quá trình lập kế hoạch và triển khai:

1. **Tắt hoàn toàn Background Full-Detail HTML Prefetch (`_warm_card_details_async` / `orchestrator.prefetch_all_details`) khi WS bị tắt**:
   - Ở chế độ Non-WS (`not ws_gate.is_ws_available(origin)`), tuyệt đối không chạy ngầm `GET /mod/*/view.php?id=<cmid>` sau mỗi lần sync — vì truy cập HTML `view.php` kích hoạt completion `*_view()` (`completionview=1`), ghi nhật ký kiểm toán `course_module_viewed` của giảng viên cho các bài sinh viên chưa hề mở, và tạo hàng đợi 20–50 GET khóa phiên PHP độc quyền.
   - Thay vào đó: Tier-2 (`mod/assign/index.php` + `mod/quiz/*`) hydrate trạng thái/điểm thẻ theo lô; chi tiết đầy đủ `view.php` chỉ tải **on-demand** đúng lúc người dùng bấm mở thẻ (kết hợp skeleton `DetailView` khi mở lạnh + SWR 0ms trên cache ấm).
   - Tách rõ `_has_detail_prefetch_credentials()` (`app_controller.py:5956-5963`) thành **`can_fetch_activity_detail()`** (dùng `can_access_web_session()` cho thao tác mở theo yêu cầu) và **`should_background_prefetch_details()`** (chỉ trả `True` khi `ws_gate.is_ws_available(origin)` là `True`; luôn `False` ở chế độ Non-WS).

2. **Chính sách Bài tập Giới hạn Thời gian (`has_timelimit_gate = True` vs Đã Bắt Đầu)**:
   - **Chưa bắt đầu (`has_timelimit_gate = True`, `view.php` dựng `<a href*="action=editsubmission" class="btn">`)**: Khóa **WebView-only fail-closed** giống hệt `team_submission = True` — ẩn bộ chọn tệp native trong `SubmissionUiPolicy`, từ chối trong `SubmissionWorkflow` bằng `SubmissionErrorCode.UNSUPPORTED_OPERATION`, và hiển thị CTA rõ ràng: `"Bài tập có giới hạn thời gian làm bài — Mở trên WebView để bắt đầu tính giờ"`. Không xây dựng mutation tự khởi động đồng hồ ở Phase 1.
   - **Đã bắt đầu (`has_timelimit_gate = False`, `timestarted > 0`, `view.php` dựng `<form action="editsubmission">`)**: Cho phép tải lên / chỉnh sửa native bình thường (không còn tác dụng phụ kích hoạt đồng hồ) và hiển thị nổi bật `.timeremaining` trên `DetailView`.

3. **Đồng bộ Cửa sổ `month_-1` Không Cào Thừa Quiz Đã Đóng**:
   - Cả `core_calendar_get_action_events_by_timesort` (`timesortfrom = month_minus_1_start_ts`) lẫn `core_calendar_get_calendar_monthly_view` đều bắt đầu từ **`month_-1`** (`[month_-1 .. month_+FETCH_MONTHS]`) trong cùng 1 Tier-1 batch (`+0` HTTP request), bảo đảm các bài tập cuối tháng trước (ví dụ 29/11 khi sync ngày 03/12) còn cho nộp muộn vẫn nhận `action.actionable == True` -> `late_status = "late_allowed"` (`[ NỘP MUỘN ]`).
   - Giới hạn chặt phạm vi fallback Tier-2 `GET /mod/quiz/view.php?id=<cmid>` chỉ cho các quiz thuộc `[month_0 .. month_+FETCH_MONTHS]`, HOẶC có mặt trong `action_events`, HOẶC khi `INCLUDE_PAST_DUE=True` — **tuyệt đối không** cào `quiz/view.php` cho các quiz `month_-1` đã đóng có ô điểm trống khi `INCLUDE_PAST_DUE=False`.

4. **Nâng cấp Background `GradeMonitor` Dual-Site (`courses` + `thnn`) Kèm Di trú Snapshot Tương thích Ngược**:
   - Nâng cấp `DataOrchestrator.check_grade_changes()` / `GradeMonitor` (`src/core/grade_monitor.py`) poll `/grade/report/overview/index.php` trên **CẢ HAI** site `courses.ut.edu.vn` và `thnn.ut.edu.vn` (tôn trọng `QuizSessionLease` / `InteractiveWebSessionLease` của từng site).
   - Đặt namespace cho khóa trong `grade_snapshot_<digest>.json` theo dạng **`"{site_id}:{course_id}"`** (ví dụ `"courses:30418"`, `"thnn:4377"`). Khi `_load_snapshot()` tải tệp cũ, tự động di trú tại chỗ mọi khóa số trần legacy `"<course_id>"` -> `"courses:<course_id>"` mà **không bắn thông báo thay đổi điểm giả** ở lần nâng cấp đầu tiên.

---

## 6. Những gì Để Lại cho Builder (What's Left to the Builder)

Các quyết định sau được trao quyền chủ động cho kỹ sư lập kế hoạch triển khai và xây dựng mã nguồn (miễn tuân thủ đúng mọi hợp đồng và bất biến ở Mục 3 & 5):

1. **Phân rã helper nội bộ trong các module mới**: Cách chia nhỏ các hàm private parsing (`_parse_filemanager_init`, `_extract_hidden_inputs`, `_parse_m405_attempt_cards`, `_parse_m403_attempt_table`, v.v.) trong `src/core/moodle/*`.
2. **Thứ tự trường nội bộ của các dataclass mới**: Các DTO nội bộ mới như `EditSubmissionContext`, `DraftAreaListing`, `FormSubmitOutcome`, `KeepAliveStats`, `ActivityChangeEvent` (chỉ cần bảo toàn đúng khóa JSON đã chốt ở phong bì `MoodleSession` và tính tương thích ngược của các dataclass công khai đang có trong `submission_models.py`, `courses/models.py`, `quiz_entry.py`).
3. **Chiến lược tổ chức tệp kiểm thử & fixture HTML**: Cách chia tệp `tests/test_moodle_*.py`, lưu fixture DOM ẩn danh cho Moodle 4.3/4.5, và sắp xếp thứ tự từng commit nhỏ bên trong mỗi Execution Slice (1–4).
4. **Chi tiết kiểu dáng Flet cục bộ**: Padding, icon và bố cục chi tiết của `_draft_warning_banner`, thanh tiến trình streaming + nút `"Hủy"`, modal cam kết nộp bài, và hộp thoại checkbox preflight `honestycheck` sao cho đồng bộ với bảng màu `C.WARNING` / `C.SAFE` / `C.ERROR` hiện hành của UTHelper.
5. **Tên tệp ADR mới** trong `docs/adr/` (ví dụ `0008-dual-site-non-ws-web-engine.md`) và định dạng mục cập nhật tương ứng trong `docs/architecture/refactoring-log.md`.

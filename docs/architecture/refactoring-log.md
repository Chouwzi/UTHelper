# Cơ sở tri thức Tái cấu trúc (Refactoring Knowledge Base)

Trạng thái: nhật ký kiến trúc lịch sử. Đây là nguồn tra cứu quyết định và bằng
chứng đã thực hiện, không phải danh sách công việc đang chờ xử lý.

Tài liệu này ghi lại các phân tích cấu trúc, quyết định kỹ thuật và tiến độ thực tế trong quá trình tái cấu trúc codebase `UTHelper` theo các nguyên lý Clean Code và SOLID.

---

## 1. Phân tích Chi tiết Giao diện & Kiến trúc Cũ

### A. SettingsView (`src/gui/components/settings_view.py`)
*   **Kích thước:** 2551 dòng.
*   **Vấn đề chính:**
    *   Hàm lồng phức tạp `open_color_picker` nằm ngay trong constructor `__init__` chiếm khoảng 80 dòng, chứa các hàm con xử lý cập nhật RGB sliders và Hex text field.
    *   Toàn bộ cấu trúc UI của các tab (Cài đặt tài khoản, Ứng dụng, Thông báo Telegram/Discord/Email, Cài đặt Theme) đều viết trực tiếp trong constructor khổng lồ.
*   **Giải pháp tái cấu trúc:**
    1.  Trích xuất logic Color Picker sang một file mới `src/gui/components/color_picker.py` chứa class `ColorPicker`.
    2.  Tách các khối giao diện theo tab ra các phương thức trợ giúp trong class `SettingsView` (ví dụ: `_build_account_settings()`, `_build_app_settings()`, `_build_notification_settings()`, `_build_theme_settings()`).
    3.  Rút gọn constructor `__init__` xuống dưới 100 dòng.

### B. DetailView (`src/gui/components/detail_view.py`)
*   **Kích thước:** 1675 dòng.
*   **Vấn đề chính:**
    *   Hàm `_do_remove_file_sync` tự thực hiện tải xuống các file muốn giữ và upload lại. Logic này nên thuộc về một Service/Controller, không nên đặt trong View.
    *   Rất nhiều dialog con (AlertDialog xác nhận xóa, chỉnh sửa thông tin) và SnackBar được khởi tạo phân tán.
*   **Giải pháp tái cấu trúc:**
    1.  Tách logic mạng và API Moodle sang `src/core/moodle_service.py`.
    2.  Phân tách giao diện bảng danh sách file và khu vực hiển thị trạng thái điểm số ra các phương thức riêng.

### C. AppController (`src/gui/app_controller.py`)
*   **Kích thước:** 1860 dòng.
*   **Vấn đề chính:**
    *   Quản lý các vòng lặp đếm ngược (`_countdown_loop_async`) và đồng bộ dữ liệu tự động (`_auto_refresh_loop_async`) ngay tại luồng xử lý chính.
*   **Giải pháp tái cấu trúc:**
    1.  Đóng gói các tác vụ nền vào một bộ điều phối độc lập hoặc tách nhỏ các hàm quản lý vòng lặp.

---

## 2. Nhật ký Tiến độ Tái cấu trúc

| Ngày | Nhánh | Giai đoạn | Công việc đã hoàn tất | Trạng thái test |
| :--- | :--- | :--- | :--- | :--- |
| 2026-07-01 | `feature/refactor-clean` | Khởi động | Thiết lập AGENTS.md, tạo nhánh mới, tạo knowledge base | Đạt 296/296 |
| 2026-07-01 | `feature/refactor-clean` | Giai đoạn 1 | Trích xuất `ColorPicker` và phân rã constructor của `SettingsView` thành các hàm trợ giúp | Đạt 296/296 |
| 2026-07-01 | `feature/refactor-clean` | Giai đoạn 2 | Tạo lớp dịch vụ `MoodleService` để gom nhóm các API; phân rã constructor của `DetailView` | Đạt 296/296 |
| 2026-07-01 | `feature/refactor-clean` | Giai đoạn 3 | Phân rã phương thức `_init_ui` khổng lồ của `AppController` thành các hàm trợ giúp nhỏ gọn, tự mô tả | Đạt 296/296 |
| 2026-07-01 | `feature/refactor-clean` | Giai đoạn 4 | Phân chia các Tab cài đặt của `SettingsView` thành các file độc lập trong thư mục `settings/` | Đạt 296/296 |
| 2026-07-01 | `feature/refactor-clean` | Giai đoạn 5 | Trích xuất `theme_presets.py` và triển khai `ViewManager` để giảm ghép cặp cho `AppController` | Đạt 296/296 |
| 2026-07-01 | `feature/refactor-clean` | Giai đoạn 6 | Trích xuất bảng danh sách file đã nộp (`SubmittedFilesTable`) của `DetailView` thành component riêng | Đạt 296/296 |
| 2026-07-01 | workspace hiện tại | Audit senior | Nghiên cứu Clean Code/SOLID/OOP/Architecture, tạo `docs/architecture/refactoring-plan.md`, cập nhật `.agents/AGENTS.md` làm rule nguồn trong repo | Test đạt 296 passed, 22 skipped; `ruff check src` còn 13 lỗi |
| 2026-07-01 | workspace hiện tại | Phase 0 | Sửa Ruff baseline, cập nhật README test count, tạo ADR boundary, thêm `tests/test_architecture_boundaries.py` để khóa dependency debt hiện hữu | Đạt 300 passed, 22 skipped; `ruff check src tests` pass |
| 2026-07-01 | workspace hiện tại | Phase 1 một phần | Trích `SubmissionWorkflow` khỏi `DetailView`, thêm tests service, siết architecture allowlist để xóa nợ `DetailView -> core.ws_functions` | Đạt 305 passed, 22 skipped; `ruff check src tests` pass |
| 2026-07-01 | workspace hiện tại | Phase 2/3 một phần | Thêm `GradeRefreshService`, mở rộng `MoodleService`, chuyển `AppController` khỏi import trực tiếp `ws_functions`, thêm tests service | Đạt 311 passed, 22 skipped; `ruff check src tests` pass |
| 2026-07-01 | workspace hiện tại | Phase 1 hoàn tất | Bổ sung DTO cho `SubmissionWorkflow`, inject workflow factory từ `AppController`, bỏ fallback tự tạo implementation trong `DetailView` | Đạt 311 passed, 22 skipped; `ruff check src tests` pass |
| 2026-07-01 | workspace hiện tại | Phase 2/3 tiếp tục | Tách `RefreshCoordinator` khỏi `AppController`; chuyển một phần đọc Moodle trong `DataOrchestrator` qua `MoodleService`; thêm tests coordinator và boundary service | Đạt 317 passed, 22 skipped; `ruff check src tests` pass |
| 2026-07-01 | workspace hiện tại | Phase 2/3 hoàn tất | Hoàn thiện refresh coordinator cho dataset/status/post-refresh scheduling; chuyển `DataOrchestrator`, `GradeMonitor`, `SubmissionWorkflow` qua `MoodleService`; khóa architecture boundary raw WS | Đạt 322 passed, 22 skipped; `ruff check src tests` pass |
| 2026-08-24 | `develop` | Bugfix Desktop Filter UI | Fix ViewManager làm mất các overlay layers (filter popup & dismiss) trên main stack sau khi chuyển view/mở detail card; dismiss popup đang mở khi điều hướng | Đạt 1547 passed, 25 skipped |
| 2026-08-24 | `develop` | Bugfix Schedule Dialog Close | Fix `TodaySchedulePanel.close_surface` đóng trực tiếp instance dialog thay vì phụ thuộc `pop_dialog()` khi có SnackBar; chuyển SnackBar sang `page.overlay` để tránh chiếm slot modal dialog stack | Đạt 1549 passed, 25 skipped |
| 2026-08-24 | `develop` | Feature Academic Radar | Triển khai hệ thống phân tích kết quả học tập Academic Radar 6 chỉ số (Tổng Lực, Nền Tảng, Bứt Phá, Giữ Nhịp, Về Đích, Trụ Vững), bộ chuẩn hóa dữ liệu Portal/Moodle, chính sách cache 1 lần/ngày, component Radar Canvas, Metric Detail Modal và thay thế toàn diện tab Bảng điểm | Đạt 1564 passed, 25 skipped |
| 2026-08-24 | `develop` | Redesign Radar Gradient | Tái thiết kế trực quan Academic Radar: gradient đa sắc mềm mại (12%-27% opacity, tông san hô/hổ phách/ngọc lục bảo tinh tế chống hiệu ứng heat map), viền polygon hào quang kép hài hòa theo tông điểm chủ đạo | Đạt 1564 passed, 25 skipped |
| 2026-08-24 | `develop` | Polish UI/UX Tab Bảng Điểm | Chuẩn hóa toàn diện visual language, spacing (4/8/12/16/20/24), hierarchy và wording: hiệu ứng hover tròn bo cong mượt mà cho nhãn node, kéo nhãn radar lại gần các node (112%-114%) chống clipping ở Giữ Nhịp, summary thẻ Nổi bật / Cần củng cố rõ ràng, câu insight khách quan phi phán xét, KPI đồng đều baseline, course list căn cột QT/Thi/TK thẳng hàng, modal chi tiết dạng stat-detail sheet loại bỏ double-negative "Hụt -3.3" -> "Giảm 3.3", và indicator độ đầy đủ dữ liệu trực quan | Đạt 1564 passed, 25 skipped |
| 2026-08-24 | `develop` | Sort Overdue Recent First | Khi lọc mức độ "Quá hạn", sắp xếp các thẻ hoạt động theo thứ tự hạn nộp từ ngày gần hiện tại nhất đến xa dần (thay vì xa tới gần) | Đạt 1565 passed, 25 skipped |
| 2026-08-24 | `develop` | Redesign Settings 2-Column Grid | Tái thiết kế toàn bộ màn Cài đặt (SettingsView) từ danh sách accordion sang mô hình Settings Hub 2-column grid 8 danh mục và In-window Detail View điều hướng mượt mà, gộp các mục cấu hình thông báo/kênh gửi/mốc nhắc toàn diện, hỗ trợ DND toggle động, theme live refresh, sticky save footer per-detail và bảo toàn 100% snapshot/persistence/autostart contract | Đạt 1570 passed, 25 skipped |
| 2026-08-24 | `develop` | Polish Settings Hub & Details UX | Polish toàn diện hệ thống Settings Hub & Detail Pages: Triển khai dirty state machine cho nút Lưu thay đổi ("Đã lưu" disabled khi sạch, "Lưu thay đổi" khi dirty, "Đang lưu..." khi saving), ẩn sticky footer ở trang Tài khoản, chuẩn hóa profile "Theo sát" (*Không bỏ lỡ gì*), 2-column touch-friendly cho loại hoạt động, hàng ngang cho kênh gửi (Gmail/Discord/Telegram), validation ràng buộc ngưỡng "Sắp tới > Cấp bách" chống lưu sai, stepper 1-10 luồng tải, ẩn/thụt lề tùy chọn khởi động con, và chuẩn hóa wording trợ giúp | Đạt 1575 passed, 25 skipped |
| 2026-08-24 | `develop` | Refine Hub Header & Cards UI/UX | Căn giữa tiêu đề "Cài đặt", chuyển phiên bản UTHelper xuống footer dưới cùng của Hub, đổi icon Cảnh báo sang ACCESS_TIME_ROUNDED chống trùng chuông thông báo, xóa text description trên các thẻ Hub, tăng kích thước icon container (42x42, border_radius 12), và căn chính giữa cả icon lẫn tiêu đề của từng thẻ cài đặt | Đạt 1575 passed, 25 skipped |
| 2026-08-24 | `develop` | Fix Milestone Chip Text Contrast | Sửa màu text và checkmark của các chip mốc nhắc deadline (1 tuần, 3 ngày, 1 ngày,...) thành màu ON_ACCENT (trắng) khi được chọn để đảm bảo tương phản cao, rõ ràng, không bị dìm màu trên nền xanh accent | Đạt 1575 passed, 25 skipped |
| 2026-08-24 | `develop` | Fix Scroll Position Reset & Button Hiding | Giữ Dashboard/Calendar mounted bên dưới DetailView trong main stack để bảo toàn 100% vị trí scroll native của Flutter khi mở/đóng thẻ bài tập; đồng thời sửa lỗi nút cuộn lên nhanh (scroll-to-top button) không ẩn khi về top bằng cách hoàn thiện nhận diện biên trên (top boundary/out of range) và tối ưu độ nhạy hysteresis | Đạt 1575 passed, 25 skipped |
| 2026-08-24 | `develop` | Dual-Layer AnimatedSwitcher Transitions | Thiết kế kiến trúc 2 tầng chuyển cảnh AnimatedSwitcher độc lập: Layer 0 `tab_switcher` thực hiện chuyển cảnh fade 2 chiều mượt mà 160ms cho các tab chính (Dashboard, Lịch, Cài đặt, Bảng điểm); Layer 1 `detail_switcher` đóng vai trò overlay độc lập mở/đóng mượt thẻ chi tiết bài tập mà không unmount Dashboard/Lịch, vừa bảo toàn 100% vị trí cuộn vừa giữ trọn vẹn hiệu ứng mở/đóng 2 chiều mượt mà | Đạt 1576 passed, 25 skipped |
| 2026-08-24 | `develop` | Clean Up Subheader Status Text | Bỏ phần đếm tiến độ nộp bài `X/Y đã nộp` / `Đã nộp hết` ở dòng trạng thái đồng bộ (`SyncStatusIndicator`) trên thanh subheader để tránh trùng lặp thông tin, giữ giao diện tinh gọn, không bị tràn/đè chữ lên các nút điều hướng (Lịch, Bảng điểm, Làm mới) trên màn hình nhỏ | Đạt 1586 passed, 25 skipped |
| 2026-09-11 | `feature/cross-platform-performance` | Fix Detail Countdown, Startup Parallel Sync & Late Submission Grouping | Khắc phục countdown DetailView bị đơ khi Dashboard giữ visible nền; kích hoạt fetch Moodle song song ngay khi khởi động (vẫn nạp cache tức thì); gộp bài tập quá hạn còn hạn nộp muộn vào nhóm Cấp bách (`critical`), badge góc phải `[ KHẨN CẤP ]`, tag góc trái `[ NỘP MUỘN ]`, đếm ngược `Còn X ngày/giờ nộp muộn` và sửa triệt để lỗi gán nhầm badge `[ AN TOÀN ]` cho bài quá hạn | Đạt 1600 passed, 25 skipped; `ruff check src tests` pass |
| 2026-11-17 | `feature/courses-tab` | Môn học / Courses & THNN Unified Workspace | Tích hợp workspace Môn học hợp nhất Courses & THNN (`core/courses/*`, `CoursesTabView`, `DocumentReaderView`, `ArchiveExplorerView`), điều hướng thích ứng 5 tab `AdaptiveNavShell` (`NavigationBar` <600px / `NavigationRail` >=600px), `CoursesCoordinator`, phím tắt `Ctrl+K`/`/`/`Esc`, cửa sổ Desktop co giãn `1120x760` (tối thiểu `420x560`), và thống kê/dọn cache xem trước + cache môn học trong `SettingsView` | Đạt 1785 passed, 25 skipped; `ruff check src tests` pass |
| 2026-11-17 | `feature/courses-tab` | Courses UX Feedback, PDF Scroll Fix, Rich Word/PPTX & In-App WebView | Khắc phục cuộn lên PDF bị phóng to (`DocumentReaderView` bỏ `InteractiveViewer`, dùng `ListView` + cuộn ngang khi zoom); chuẩn hóa `/ux-feedback` (skeleton + `PaneLoadingOverlay` + `PaneErrorOverlay` + `SnackBar` tải file, bỏ header lặp ở `PaneAssignmentView`/`DetailView`, hiển thị `Không giới hạn`); nâng cấp render `.docx`/`.doc`/`.pptx`/`.ppt` (`AlternateContent`, OMML math, hyperlink, numbering, bảng gộp ô/ẩn viền, layout placeholder, group transform, crop ảnh, SmartArt, Chart); mở trực tiếp mọi liên kết HTTP(S) bằng `CoursesWebViewPane` ngay trong ứng dụng | Đạt 1801 passed, 25 skipped; `ruff check src tests` pass |
| 2026-11-18 | `feature/courses-tab` | WebView2 Native Fix, Quiz Review UX, High-Fidelity Word OOXML & Fast Download/Cache Engine | Sửa dò Edge WebView2 0-arg trên Windows Desktop (`CoursesWebViewPane` + `WindowsWebView2Dock` nạp cookie bất đồng bộ, đồng bộ 60fps, khử triệt để rò rỉ JS/CSS thô trên SPA ngoài như Zalo/Google Meet và HTML Moodle); tái thiết kế toàn diện Xem lại bài làm Quiz (`CourseActivityService` + `QuizActivityView`: đánh số tuần tự `Câu 1..N`, gỡ tiền tố GIFT `::CODE::[html]`, bóc tách lựa chọn A/B/C/D + đối chiếu `.rightanswer`, thẻ tổng quan điểm/độ chính xác, bộ lọc `Tất cả`/`Câu sai`/`Câu đúng` & lưới nhảy nhanh câu hỏi); nâng cấp engine Word OOXML độ chính xác cao (`theme1.xml`, kế thừa đệ quy `styles.xml`, đánh số phân cấp `%1.%2.`, `footnotes`/`endnotes`, kích thước ảnh `wp:extent`, bảng `tblGrid`/`vMerge`/Quốc hiệu, trang giấy A4 thu phóng & `Bản in A4`); tối ưu tốc độ tải & đa tầng cache (tải phân mảnh 64 KB kèm tiến trình `%` + `MB/s`, gộp tải trùng `SingleFlight`, đồng bộ song song `courses` + `thnn`, bỏ gọi thừa `mod_page`, RAM cache `CourseCacheStore`, LRU cache `ConvertedDocument`, dựng trước tài liệu ngoài luồng UI và prefetch nền thông minh) | Đạt 1805 passed, 25 skipped; `ruff check src tests` pass |
| 2026-11-18 | `feature/courses-tab` | Fix Live WebView2 Py3.14, Cloudflare HTTP 403 Moodle Sync & Responsive Word Auto-Scale | Cài đặt và khai báo bắt buộc `webview2-Microsoft.Web.WebView2.Core==3.2.1` cho Windows (`sys_platform == 'win32'`) trên cả môi trường Python 3.14, đồng thời gia cố `WindowsWebView2Dock` (dò cây tiến trình cha-con `python.exe <-> flet.exe`, khóa chủ sở hữu `GWLP_HWNDPARENT`, tự động bám sát biên phải/dưới theo `GetClientRect` 60fps); khôi phục `urllib.request.urlopen` chuẩn trong `core/client.py` khắc phục triệt để lỗi Cloudflare chặn `HTTP 403` trên `POST` WS API làm treo `Đang đồng bộ với Moodle...`, kèm fallback trạng thái an toàn trong `DetailView`; bổ sung tự động co giãn tỷ lệ trang Word/Slide/PDF (`DocumentReaderView.sync_bounds` + `fit_ratio`) vừa khít 100% bề ngang Pane 3 không mất lề phải | Đạt 1806 passed, 25 skipped; `ruff check src tests` pass |
| 2026-11-18 | `feature/courses-tab` | Apple HIG Courses Redesign, Grades Bento UI, 0ms PDF Dark/Light & Portal Current-Term Sync | Tích hợp API Portal môn đăng ký học kỳ hiện tại (`PortalClient.fetch_current_semester_courses`: `/hoctap/hocky` + `/hoctap/montheoky/{idDot}`) đồng bộ song song 3 luồng trong `CourseCatalogService` (đối chiếu `maHocPhan`/`tenMonHoc` có khóa học kỳ chống nhầm môn học lại, lưu bền vững `CourseCacheStore`), mặc định lọc `Kỳ hiện tại (N)` kèm huy hiệu `{credits} TC` trên `CoursesTabView`/`CourseListPane` và cho phép chuyển thủ công sang `Tất cả` hoặc kỳ bất kỳ; tái thiết kế toàn diện tab `Điểm môn` theo chuẩn Apple HIG Bento + Inset-Grouped (`CourseDetailPane`: thẻ tổng quan điểm trung bình có trọng số/tổng kết + xếp loại `Xuất sắc`/`Khá · Tốt` + KPI, tự bóc trọng số `(20%...)`/`(40%...)` từ tiêu đề UTH, khử nhiễu `0.00 %` & `-`, xếp mục đã chấm lên đầu và gom mục chưa chấm vào ngăn thu gọn `Chưa có điểm / Bài tự luyện`); nâng cấp toàn diện giao diện Môn học theo Apple Cupertino Segmented Pill Control, icon squircle ngữ nghĩa, chọn thẻ `O(1)` tại chỗ (`_card_map`) không dựng lại danh sách; triệt tiêu hoàn toàn độ trễ đổi Dark/Light trên PDF & tài liệu (`_DARK_LUMA_LUT` C-speed, PNG `compress_level=1`, RAM LRU 28 trang `peek_cached_page_png`, pre-warm nền chế độ đối nghịch và `AnimatedSwitcher` 150ms mượt mà); sửa dứt điểm lỗi Flutter `ErrorWidget` mảng xám do truyền `ft.Border` vào `ExpansionTile.shape` (`OutlinedBorder`) và `ft.Padding` vào `Container.margin` (`Margin`), kèm test khóa kiểu MRO cho toàn bộ điều khiển Flet | Đạt 1812 passed, 25 skipped; `ruff check src tests` pass |
| 2026-11-18 | `feature/courses-tab` | Polish Apple HIG Visual Restraint on Grades & Quiz Review | Tiết chế màu sắc và đường kẻ theo chuẩn Apple HIG (`CourseDetailPane` + `QuizActivityView`): gỡ bỏ hoàn toàn các vạch dọc màu xanh/đỏ bên trái mỗi dòng điểm & câu hỏi, bỏ thanh `ProgressBar` ngang trong thẻ Hero Điểm môn, dưới từng con điểm và trong thẻ tổng quan Quiz Review; chuyển điểm số/KPI/huy hiệu trọng số về mực chính trung tính sắc nét (`C.TEXT_PRIMARY` / `C.SURFACE_ELEVATED`) kết hợp đường phân tách mảnh `Divider` tinh gọn, chỉ giữ sắc thái màu ngữ nghĩa cho duy nhất nhãn xếp loại tổng quan và điểm cảnh báo thấp (`< 5.0`) | Đạt 1812 passed, 25 skipped; `ruff check src tests` pass |
| 2026-11-18 | `feature/courses-tab` | Fix Moodle Synthetic index.html Raw HTML Leak & Inline Label Cards | Loại bỏ tệp nội bộ ảo `index.html`/`structure` của Moodle trên `mod_page`/`mod_label`/`mod_book` (`providers.py`, `real_module_attachments`), ẩn hoàn toàn các `mod_label` khoảng trắng rỗng (`<div class="no-overflow"><p>   </p></div>`), hiển thị trực tiếp nội dung thông báo & nút liên kết Meet/URL của `mod_label` ngay trong từng chương (`CourseDetailPane._label_inline_card`), định tuyến `page`/`book`/`label` đã lưu cache sang `RichContentActivityView`/inline reader thay vì tải `index.html`, và bổ sung bộ chuyển đổi `.html`/`.htm` sang Markdown + HTML sạch chống rò rỉ thẻ HTML thô trong `DocumentReaderView` | Đạt 1814 passed, 25 skipped; `ruff check src tests` pass |
| 2026-11-18 | `feature/86-class-schedule-notification` | Refactor Class-Schedule Reconcile Use Case | Chuyển use case `_reconcile_class_schedule_notifications` (~99 dòng) từ `AppController` sang `NotificationManager.reconcile_class_schedule_notifications` (thêm `asyncio.Lock` tuần tự hóa các lần reconcile, re-check danh tính tài khoản sau mỗi await để không ghi đè lịch của tài khoản mới); `AppController` chỉ còn delegate qua `_fetch_tomorrow_sessions` + `identity_getter` | Test suite xanh, `ruff check src tests scripts` pass |
| 2026-11-19 | `feature/86-class-schedule-notification` | Harden Class-Schedule Notification Races (Review round 4-5) | Trong `NotificationManager.reconcile_class_schedule_notifications`: snapshot danh tính/tài khoản ngay khi tạo task, bỏ qua guard danh tính đối với `clear_only=True`, gắn `credentials_available` vào `enabled`, và bắt riêng `ScheduleAuthenticationError` để đặt `enabled=False` + dọn lịch cũ thay vì nuốt lỗi rồi vẫn lên lịch từ cache. `TodayScheduleCoordinator.ensure_today`/`refresh("startup")` chỉ dùng cache khi cả username lẫn password đều có, nhánh credentials_changed gọi `refresh("credentials_changed")` thay vì `ensure_today`, `_on_login_success` xếp `clear_only` trước `refresh("login")`. `PortalClient` thêm token generation counter để `clear_token()` không thể bị một fetch chậm khôi phục. Native: nhánh `logout` của Android/iOS chỉ dọn dữ liệu Moodle (lịch Portal chuyển qua `schedule_class_sessions([], enabled=false)`), lần teardown cũng gỡ banner class đã hiển thị trên tray. | Đạt 1671 passed, 25 skipped; `ruff check src tests scripts extensions/flet_uth_background_sync/tests` pass |
| 2026-11-21 | `feature/store-distribution-chplay-msstore` | Store M1 Security, Privacy & Autostart UI Hardening | Loại bỏ lưu plaintext secret trên Android trong `src/config.py` qua `SecretStoreBackend` / `AndroidSecretBackend` (`AppSecretVault` `AndroidKeyStore`) và startup migration an toàn trong `AppController._startup_android_sequence`; vệ sinh log lỗi `TelegramNotifier` / `DiscordNotifier` và bắt buộc `https://` cho webhook; pin redirect & `https://` cùng giới hạn payload 8 MiB trong `PortalClient`; siết chặt `windows_update._launch_elevated_handoff` (bỏ fallback `%TEMP%`, kiểm tra symlink/reparse point, tạo thư mục với `SE_DACL_PROTECTED`, ghi file `O_EXCL`, `System32` cwd); đưa `_autostart_status` ra ngoài `_sw_start_minimized_container` để hiển thị trạng thái StartupTask khi tắt; cập nhật `docs/PRIVACY.md`. | Đạt 270/270 owned + boundary tests (373/373 gồm packaging/UI); `ruff check src tests` pass |
| 2026-11-21 | `feature/store-distribution-chplay-msstore` | Store M1 Integration Build & Release Gate Verification | Cập nhật 3 path `variants/apk_lts/` trong `tests/e2e_store_distribution/test_tier1_auto_update_lts.py` và `test_tier4_real_world_scenarios.py`; bổ sung loại bỏ `androidx.work.impl.foreground.SystemForegroundService` trong `scripts/prepare_android_flutter_project.py` + dọn `PYTHONHOME`/`UV_INTERNAL__PYTHONHOME` trong `scripts/build_android.ps1`; cập nhật `scripts/verify_android_release.py` đọc `assets/app.zip` (`base/assets/app.zip` trong `.aab` thực tế); build & kiểm chứng thật CH Play `UTHelper.aab` (110.7 MB, 0 `ApkUpdate*`/`UthUpdate*` trong dex, không còn `ForegroundService`, `extractNativeLibs="false"`, `BundleConfig.pb` 16 KB, `verify_android_release.py` pass 12/12 checks) và MS Store `-SignMode test` `.msix` (65.09 MB, `verify_msix_release.ps1` pass 10/10 checks không gồm WACK admin). | Full suite đạt **2188 passed, 25 skipped**; `ruff check src tests scripts extensions/flet_uth_background_sync/tests extensions/flet_uth_background_sync/src` pass |
| 2026-11-21 | `codex/84-embedded-quiz` | Embedded Quiz M2 Integration, WebView Hardening & Bootstrap Fix | Merge `origin/develop` (`9788310`, `--no-ff`), giải quyết sạch 3 conflict (`.github/workflows/build-android.yml`, `.github/workflows/ci.yml`, `refactoring-log.md`); chặn subframe không phải `https://`/`about:blank` trên Android bằng `regexToCancelSubFramesLoading`, tắt DevTools (`isInspectable: false`), sửa rò rỉ main-frame `onCreateWindow -> false` trên Windows/iOS qua offstage cancelling sink + kiểm tra `onLoadStart`, đồng bộ origin parity `TrustedMoodleUri`, retry xóa thư mục WebView2 + `UthQuizSessionCleaner` dọn profile/cookies khi đổi tài khoản/logout, sửa treo `uv` trampoline (`PYTHONHOME`/`UV_INTERNAL__PYTHONHOME`) + timeout/low-disk/opt-out/`sys.path` rollback trong `quiz_client_bootstrap.py` & `src/main.py`, polish UX SEB/closed và guard `build-msstore.yml`/`verify_windows_bundle.py`. | **2340 passed, 25 skipped**, Ruff pass, Flutter (`flet_uth_quiz`) 23/23 pass, `verify_windows_bundle.py` pass |
| 2026-11-21 | `codex/84-embedded-quiz` | Embedded Quiz M2 Iteration 2 Hardening | Loại bỏ các file sinh bởi Flutter (`.flutter-plugins-dependencies`, `pubspec.lock`, `.flutter-plugins`, `.packages`, plugin registrant) khỏi `_client_fingerprint()` để `py src/main.py` luôn dùng lại bản Windows client đã cache; phát hiện SEB/closed/exhausted ngay trên phản hồi POST `startattempt.php` trong `QuizPreparedEntry.enter()` và đưa `requires_safe_exam_browser` vào nhánh unavailable của `QuizPlayerView`; dọn persisted quiz sessions trong `AppController._complete_login_success` khi đổi tài khoản và player đang ẩn; siết `quizSubframeCancelRegex` (`(?![\s\S])`, `[^\x00-\x1f\x7f\\]*`, chặn `\x80-\x9f` ở authority, đối chiếu Java 21 + Dart) và thêm monotonic counter `_profileFallbackCounter` + kiểm tra live `activePaths` trong `sweepQuizProfileDirectories`. | **2348 passed, 25 skipped**, Ruff pass, Flutter (`flet_uth_quiz`) 25/25 pass, `verify_windows_bundle.py --expected-version 2.5.1` pass |
| 2026-11-21 | `codex/84-embedded-quiz` | Embedded Quiz M2 Iteration 3 MSVC STL1011 Fix | Điều tra lỗi biên dịch Windows `STL1011` (`error C2338` trên `<experimental/coroutine>`) ở `flutter_inappwebview_windows` (`flutter_inappwebview: 6.1.5`, bản stable mới nhất; bản `6.2.0-beta.3`/`0.7.0-beta.3` vẫn dùng `cxx_std_17` và WIL `1.0.250325.1` có `#include <experimental/coroutine>` trong `wil/cppwinrt_helpers.h`). Bổ sung an toàn `/D_SILENCE_EXPERIMENTAL_COROUTINE_DEPRECATION_WARNINGS` vào biến môi trường `CL` (append không ghi đè cờ sẵn có) trong `.github/workflows/build-msstore.yml`, `.github/workflows/release.yml`, `.github/workflows/package-benchmark.yml`, `scripts/build_windows_release.ps1` và `src/platform_utils/quiz_client_bootstrap.py` (`_with_msvc_experimental_coroutine_cl_flag`); cập nhật hướng dẫn `docs/guides/windows-packaging.md`, `docs/guides/store-distribution-submission.md` và thêm regression tests trong `tests/test_quiz_packaging.py`, `tests/test_release_hardening.py`. | **2355 passed, 25 skipped**, Ruff pass, Flutter (`flet_uth_quiz`) analyze + 25/25 pass, `ensure_windows_quiz_client` + `prepare_windows_bundle.py` + `verify_windows_bundle.py --expected-version 2.5.1` pass |
| 2026-11-22 | `fix/nav-settings-mobile-layout` | Milestone 1: Navigation Latency, Hover, Settings Snap-back & Mobile Layouts (F1–F9) | Khắc phục độ trễ 3s & kẹt hover khi chuyển `Lịch -> Bảng điểm` trên Desktop (F1), độ trễ 3s mở `Lịch` trên Mobile (F2), độ trễ 0.2–0.5s chuyển tab (F3), lỗi nhảy ngược về `Cài đặt` khi thoát sang tab khác & lựa chọn `"not_asked"` của `privacy_section` (F4), rớt dòng nhãn `NavigationBar` (`Tổng quan`, `Bảng điểm`) (F5), cắt chip học kỳ & thiếu `on_resize` trên Mobile ở `Môn học` (F6), rớt dòng tiêu đề `Bảng điểm` (F7), lệch/khuất `Hồ sơ học tập` & nhãn `Giữ Nhịp` trên Radar (F8), và tràn/khuất chữ trong dialog `Tính GPA mong muốn` & `MetricDetailSheet` (F9). File đã chạm: `src/gui/app_controller.py`, `src/gui/view_manager.py`, `src/gui/core/theme.py`, `src/gui/components/courses/adaptive_nav.py`, `src/gui/components/courses/course_list_pane.py`, `src/gui/components/courses/_shared.py`, `src/gui/components/calendar_view.py`, `src/gui/components/grade_overview_view.py`, `src/gui/components/settings_view.py`, `src/gui/components/settings/privacy_section.py`, `src/gui/components/academic_radar/{grade_list_view,radar_card,radar_chart,gpa_target_card,graduation_gpa_card,metric_detail_sheet}.py`, cùng regression tests trong `tests/{test_courses_app_integration,test_courses_m3_mobile_ui,test_grade_overview_view,test_rail_navigation,test_settings_view_state,test_terms_dialog,test_theme_accessibility,test_view_manager_calendar}.py`. | **2906 passed, 26 skipped**; `ruff check src tests` pass |
| 2026-11-22 | `fix/nav-settings-mobile-layout` | Milestone 1 CI Fix: Theme Isolation & `_rebuild_colors` Guards | Khắc phục lỗi CI Python 3.12/3.13/3.14 trên PR #126 tại `test_leaving_clean_settings_for_all_four_tabs_never_snaps_back_to_settings`: đồng bộ khôi phục và cô lập `load_theme_from_settings()` trong `tests/test_rail_navigation.py` (tránh lệch `C` với default `COLOR_*` khi runner không có `settings.json`), bổ sung kiểm chứng ép `_rebuild_colors` thật khi thoát Cài đặt, và phòng vệ `getattr(..., None)` cho các control tùy chọn trong `AppController._rebuild_colors` (`src/gui/app_controller.py`) để an toàn với partial controller double mà vẫn giữ nguyên hành vi. | CI suite & `ruff check src tests` pass |
| 2026-11-22 | `feature/grades-gpa-two-tab-popup` | Milestone 2: Current-Semester GPA Fallback, 2-Tab Course Popup & Scroll Fix (F10–F12) | Tính fallback `gpa_10`, `gpa_4` (qua `course_point4`) và `credits_earned` cho học kỳ hiện tại khi `tongKetDot` của Portal rỗng/thiếu trong `src/core/academic_radar/calculator.py` & `gpa_planner.py` (giữ Portal summary là nguồn ưu tiên và trả `None` khi chưa có môn hợp lệ có điểm cuối) (F10); bảo toàn `0.0`, `"isDat": None`, `class_code`, `pass_status` và các trường Portal chưa map vào `extra_portal_fields` (`src/core/academic_radar/{models,normalizer}.py`), trích xuất renderer điểm Moodle dùng chung `src/gui/components/courses/grade_rows.py` từ `course_detail_pane.py`, bổ sung lookup `CourseCacheStore` + fetch theo yêu cầu `CourseCatalogService` (dự phòng `CourseGradeMonitor`) trong `AppController` & `course_grade_table.py`, và nâng cấp popup môn học thành 2 tab `Portal` \| `Course` responsive mobile không lặp lại `QT/Thi/TK` (`course_components_dialog.py`, `grade_overview_view.py`) (F11); đặt `autofocus=False` cho `KeyboardListener` trên 6 dialog của `academic_radar`/`GradeOverviewView`, chuyển tiếp `on_dismiss`, thêm guard giữ/khôi phục đúng vị trí cuộn `GradeOverviewView._scrollable_content` và `GradeOverviewView.handle_back()` vào `AppController._navigate_back()` để chống giật scroll lên đầu khi đóng popup (F12). File đã chạm: `src/core/academic_radar/{calculator,gpa_planner,models,normalizer}.py`, `src/gui/app_controller.py`, `src/gui/components/{course_grade_table,grade_overview_view}.py`, `src/gui/components/courses/{course_detail_pane,grade_rows}.py`, `src/gui/components/academic_radar/{course_components_dialog,expected_grade_dialog,gpa_detail_sheet,metric_detail_sheet,radar_card}.py`, cùng regression tests trong `tests/{test_academic_radar_calculator,test_academic_radar_service,test_grade_overview_view,test_gui_app_controller}.py`. | **2958 passed, 26 skipped** (bao gồm `tests/`, `extensions/flet_uth_quiz/tests/`, `extensions/flet_uth_background_sync/tests/`); `ruff check src tests` pass |
| 2026-11-22 | `feature/grades-gpa-two-tab-popup` | Milestone 2 Iteration 2: Hardening Edge Cases, Mobile KV Layout & Modal Scroll Guard Races | Phòng vệ `summary=None` và chuẩn hóa `_optional_float` trong `calculate_total_power` (`calculator.py`), đồng bộ `_parse_float` & `CourseEligibilityResolver.resolve` với `bool`/`nan`/`inf`/dấu phẩy/tín chỉ `"-"` (`normalizer.py`, `eligibility_resolver.py`) (F10); không để `CourseGradeMonitor` cũ che khuất `CourseSummary` đã khớp khi cache rỗng và yêu cầu `len(s_code) >= 6` khi khớp tiền tố (`app_controller.py`, `course_grade_table.py`); cân bằng tỷ lệ flex `2:3` + `ELLIPSIS` trong `_build_kv_row` cho màn hình 360px và suy diễn `Kết quả` qua `course_point4 >= PASS_POINT` khi `pass_status=None` (`course_components_dialog.py`) (F11); gỡ `_closed_dialog_offsets` để `_end_modal_scroll_guard` lũy đẳng, chỉ khôi phục scroll khi `_open_dialog_tokens` rỗng, xóa `_active_dialog_closer` ngay khi bắt đầu đóng qua `handle_back()`/`on_closing`, gọi `_notify_dismiss()` khi `pop_dialog()` fallback, và đồng bộ `inset_padding`/`content_padding` mobile cho `GpaDetailSheet` & `ExpectedGradeDialog` (`grade_overview_view.py`, `course_components_dialog.py`, `metric_detail_sheet.py`, `radar_card.py`, `gpa_detail_sheet.py`, `expected_grade_dialog.py`) (F12), cùng regression tests trong `tests/{test_academic_radar_calculator,test_academic_radar_service,test_grade_overview_view,test_gui_app_controller}.py`. | **2964 passed, 26 skipped** (bao gồm `tests/`, `extensions/flet_uth_quiz/tests/`, `extensions/flet_uth_background_sync/tests/`); `ruff check src tests` pass; `test_architecture_boundaries.py` 5/5 pass |
| 2026-11-23 | `feature/doc-viewer-speed-cookies` | Milestone 3: Offline PDF.js Viewer, PPTX->PDF & WebView2 Fix, Cookie Persistence & Speed Optimization (F13–F16) | Đóng gói `pdfjs-dist@4.10.38` offline (`tools/office-viewer/{package.json,build.mjs}`, `src/assets/pdf_viewer/*`) với `LocalPreviewServer` (`.mjs` MIME, `worker-src 'self'`, `/pdf-viewer/<token>/`), `prepare_pdf_viewer`, định tuyến Mobile PDF sang `pdf_host.html` theo `session.can_render_images`, thu gọn toolbar PDF `<600dp` 1 hàng + sub-row tìm kiếm, và cập nhật CI/packaging scripts (F13); bỏ `exit 2` ở `windows_office_bridge.py` (`$owned` COM + fallback LibreOffice `-env:UserInstallation` cô lập), cache PDF chuyển đổi theo SHA-256 trong `PreviewFileCache`, khắc phục blank `#FFFFFF` ở `WindowsWebView2Dock` (PerMonitorV2 DPI trên STA thread, Z-order/`WS_EX_TOPMOST`/`GA_ROOTOWNER`/`GW_HWNDPREV`, `_paint_ready` + `postMessage` từ `viewer_common.js`), và đưa render PPTX sang `pptx_worker.js` với LRU 5 slide + watchdog 12s/14s fallback (F14); triển khai cookie persistence ("Hướng A") theo từng tài khoản (`acct_<sha256>`, `is_in_private_mode_enabled=False`) trên Desktop, origin-scoped `_purgeQuizOriginStore` trên Mobile `flet_uth_quiz` giữ nguyên cookie đăng nhập/portal cho `flet_webview`, và đóng WebView trước khi dọn persisted session khi đăng xuất/đổi tài khoản tại `AppController` (F15); tối ưu tốc độ tải & đọc tài liệu: bỏ `convert_document_bytes` dư thừa khi dùng WebView OOXML, kiểm tra gói Office không giải nén media nén (`is_supported_office_package*`), HTTP/1.1 Keep-Alive + `ETag`/`304` + `register_file` stream từ đĩa ở `LocalPreviewServer`, `stage_and_commit` ở `PreviewFileCache`, nhả `_session_lock` qua `_session_generation` + bỏ `_throttle()` tải file + `_stream_bounded_response` theo chunk ở `MoodleClient`, và nâng prefetch lên 4 tài liệu `<= 5 MiB` song song (F16). File đã chạm: `tools/office-viewer/*`, `src/assets/{pdf_viewer,office_viewer}/*`, `.github/workflows/{build-android,build-msstore}.yml`, `scripts/{verify_android_release,package_unsigned_ipa,verify_windows_bundle}.py`, `scripts/verify_msix_release.ps1`, `src/core/{client,courses/{catalog_service,local_preview_server,office_viewer_service,preview_cache,providers,windows_office_bridge}}.py`, `src/gui/{app_controller,components/courses/{document_reader_view,embedded_webview_host,webview_pane},controllers/courses_coordinator}.py`, `extensions/flet_uth_quiz/flutter/flet_uth_quiz/lib/src/{quiz_cookie_policy,quiz_player_control,quiz_web_storage}.dart`, cùng Dart & Python tests (`tests/test_m3_doc_viewer_cookies_speed.py`, v.v.). | Đã triển khai và kiểm chứng đầy đủ bằng `ruff`, `py_compile`, `npm audit`, `flutter analyze`/`flutter test`, và full CI `pytest` sau lần sửa cuối |
| 2026-11-23 | `feature/doc-viewer-speed-cookies` | Milestone 3 Iteration 2: Stream Truncation, Chunked POST Desync, Stealth ZIP Bomb & Hygiene Hardening | Siết kiểm tra cắt cụt trong `src/core/client.py:_stream_bounded_response` (bắt buộc `raw_read >= total_len` khi có `Content-Length`, kiểm tra `decompressor.eof` sau `flush()` cho `Content-Encoding: gzip`, và bắt `zlib.error`/`EOFError` để `PreviewFileCache.stage_and_commit` không commit file lỗi); từ chối `Transfer-Encoding` trên `POST /session/...` với `501 Not Implemented` + `Connection: close` + `close_connection=True` (và kiểm tra đọc đủ `Content-Length`) trong `src/core/courses/local_preview_server.py:_serve_session`; stream-verify giới hạn giải nén thực tế cho các entry non-XML nén (`compress_type != ZIP_STORED`) trong `src/core/courses/office_viewer_service.py:_validate_zip_package` (dừng ngay khi vượt `item.file_size` hoặc `_MAX_TOTAL_UNCOMPRESSED_BYTES`) trong khi giữ `ZIP_STORED` O(1); hủy `renderTask`/`textLayer` đang chạy và tăng `renderGeneration` trong `src/assets/pdf_viewer/pdf_host.js:applyZoom`; kiểm tra `catalog_service._cache` trước `_cache_store` trong `src/gui/controllers/courses_coordinator.py:reset_for_account_switch`; bổ sung `src/assets/pdf_viewer/** text eol=lf` vào `.gitattributes`, khôi phục CRLF/LF trên `docx-preview.txt`, xóa `pubspec.lock` sinh ra khi test, và bổ sung 5 regression tests trong `tests/test_m3_doc_viewer_cookies_speed.py`. | **2988 passed, 26 skipped** (full CI `pytest`), `ruff check src tests scripts` pass, `py_compile` pass, `npm audit` 0 vuln, `flutter analyze`/`flutter test` 28/28 pass |
| 2026-11-23 | `feature/doc-viewer-speed-cookies` | Milestone 3 CI Fix: Linux Runner `pypdfium2`-Free Native PDF Outline & `shutil._winapi=None` Remediation | Khắc phục 2 lỗi CI Linux (`ubuntu-latest` Python 3.12/3.13/3.14) trên PR #130: (1) trong `tests/e2e_courses/test_tier4_workflows.py` (`test_scenario3_nested_zip_archive_pdf_outlines_bottomsheet_and_back`), monkeypatch `coord.build_webview_host` trả về `None` để kịch bản mục lục `BottomSheet` native của PDF không bị định tuyến sang `pdf.js` WebView khi runner Linux thiếu `pypdfium2` (`can_render_images=False`); (2) trong `tests/test_m3_doc_viewer_cookies_speed.py` (`test_f14_windows_office_bridge_does_not_abort_when_open_and_supports_libreoffice`), monkeypatch `windows_office_bridge.shutil.which` trả về `None` khi giả lập `sys.platform = "win32"` trên Linux để tránh `shutil._winapi.NeedCurrentDirectoryForExePath` (`_winapi=None`) khi `C:\Windows\...\powershell.exe` không tồn tại. | **2988 passed, 26 skipped** (full CI `pytest`), 194/194 `e2e_courses` + M3 pass khi giả lập thiếu `pypdfium2`/`pymupdf`, 7/7 F14–F15 pass khi giả lập `shutil._winapi=None`, `ruff check src tests scripts` pass |
| 2026-11-23 | `perf/quiz-webview-no-fullscreen` | Milestone 4: Quiz WebView Performance, Opening Speed & No Fullscreen (F17–F19) | Gỡ bỏ ép buộc toàn màn hình trên Desktop (`QuizPlayerView._enter_desktop_fullscreen` / `_restore_desktop_window`) kể cả khi `secure_window=True`, giữ quiz chạy gọn trong cửa sổ co giãn hiện tại cùng immersive nav-bar (F17); tối ưu tốc độ mở Quiz WebView: trích xuất `sesskey` từ HTML phản hồi `POST /login/index.php` để bỏ qua `GET /my/` dư thừa và bọc `login_session` trong `_session_lock`, nhân bản cookie phiên an toàn từ `orchestrator.client`/`thnn_client` sang client quiz cô lập qua `prepare_quiz_entry(..., existing_client=...)` kèm fallback về `login_session(force=True)` nếu hết hạn và warm-back chống mất phiên, nối `client_provider` từ `AppController`, bổ sung `UthQuizSessionCleaner.prewarm(session_key)` chạy song song khi `open_activity()`, đồng thời tái sử dụng `WebViewEnvironment` + thư mục cache HTTP/V8 Windows qua `QuizWindowsEnvironmentCache` có giới hạn LRU và chỉ giải phóng khi đăng xuất/đổi tài khoản, bảo toàn trọn vẹn chính sách cookie M3 "Hướng A" (F18); xử lý giật/lag WebView bằng cách bật tường minh `useHybridComposition`, `cacheEnabled`, `cacheMode: LOAD_DEFAULT`, `hardwareAcceleration`, `domStorageEnabled`, `databaseEnabled`, thay `Offstage` bằng `buildQuizMainWebViewLayer` (`IgnorePointer` + `ExcludeFocus` + `GlobalKey`), nhả `_session_lock` và hỗ trợ `gzip` trong `MoodleClient.open_session_raw()`, và thêm LRU cache tài nguyên tĩnh an toàn trong `LocalPreviewServer._serve_session()` (F19). File đã chạm: `src/core/{client,quiz_entry,quiz_web_session}.py`, `src/core/courses/local_preview_server.py`, `src/gui/{app_controller,components/quiz_player_view}.py`, `extensions/flet_uth_quiz/src/flet_uth_quiz/quiz_player.py`, `extensions/flet_uth_quiz/flutter/flet_uth_quiz/lib/src/{quiz_player_control,quiz_profile_storage,quiz_session_cleaner,quiz_webview_settings}.dart`, cùng regression tests trong Python & Dart (`tests/{test_m4_webview_perf,test_quiz_entry,test_quiz_player_ui,test_quiz_web_session}.py`, `extensions/flet_uth_quiz/tests/test_quiz_package_contract.py`, `extensions/flet_uth_quiz/flutter/flet_uth_quiz/test/{quiz_player_control,quiz_profile_storage,quiz_webview_settings}_test.dart`). | **2999 passed, 26 skipped** (full CI `pytest`), `ruff check src tests extensions/flet_uth_quiz/src extensions/flet_uth_quiz/tests` pass, `flutter analyze --no-pub` 0 issues, `flutter test` **33/33 passed** |
| 2026-11-23 | `perf/quiz-webview-no-fullscreen` | Milestone 4 Iteration 2: Windows Environment Cache Concurrency, Close Cleanup Serialization & LocalPreviewServer Cache Hardening | Khắc phục 4 race condition trên Flutter Windows (`quiz_profile_storage.dart`, `quiz_player_control.dart`): đăng ký đồng bộ `QuizWindowsEnvironmentEntry` + `activeProfilePaths` trước mọi `await` trong `QuizWindowsEnvironmentCache.acquire()` để gộp `prewarm` + `_prepare` và chống rò rỉ `activeMountCount=1` khi `releaseMount()` chạy lúc đang tạo thư mục/environment; theo dõi `_disposingPathCounts` + kiểm tra sở hữu trong `_disposeEntry()` để không xóa nhầm `activeProfilePaths` khi key được tái sử dụng; bổ sung `sessionEpoch`, `bumpSessionEpoch`, `runCloseCleanup`, `waitForCloseCleanup` để tuần tự hóa & chặn `_cleanupWindowsSessionOnClose` xóa nhầm cookie khi đóng-mở lại nhanh cùng `sessionKey` và để `disposeInactive()` chờ cleanup hoàn tất trước `disposeEnvironment()`. Khắc phục 2 lỗ hổng cache trên Python (`local_preview_server.py`, `client.py`): chỉ cho phép `_session_asset_cache` trên `GET` để `HEAD` không đầu độc cache `GET` bằng `b""`, và theo dõi `Set-Cookie` ở cả response cuối lẫn redirect hop qua `_SameMoodleOriginRedirectHandler` + `MoodleClient.pop_last_open_session_has_set_cookie()` nhằm bỏ qua cache và trả `Cache-Control: no-store, private` khi upstream có `Set-Cookie` (giữ nguyên contract 4-tuple của `open_session_raw()`). Siết `quiz_entry.py` truyền `client._session_owner` cho `warm_existing_client_from_quiz_login`, dọn `pubspec.lock` không theo dõi, và bổ sung 4 regression tests Dart + 4 regression tests Python (`quiz_profile_storage_test.dart`, `quiz_player_control_test.dart`, `tests/test_m4_webview_perf.py`). | **3003 passed, 26 skipped** (full CI `pytest`), `ruff check src tests extensions/flet_uth_quiz/src extensions/flet_uth_quiz/tests` pass, `flutter analyze --no-pub` 0 issues, `flutter test --no-pub` **37/37 passed** |
| 2026-11-23 | `docs/rust-tauri-native-migration-roadmap` | Milestone 5: Rust + Tauri v2 + Kotlin + Swift Gradual Migration Architecture ADR & Roadmap (F20) | Kiểm kê codebase hậu M4 (`5714b64`: 170 file Python `src/` / 85,669 dòng, 68 file `src/core/` / 29,843 dòng, 180 file `tests/`, 26 file `src/assets/` gồm 24 file viewer, 110.7 MB `.aab`, 65.09 MB `.msix`) và ban hành kiến trúc chuyển dịch dần 6 giai đoạn (Phase 0–5): tạo `docs/adr/0006-rust-core-tauri-native-migration.md` (chốt `uthelper-core` thuần Rust tách khỏi `tauri`/`pyo3`/`uniffi`, `Tauri v2 + Svelte 5 + Tailwind v4` trên PC, `Kotlin/Jetpack Compose` + `Swift/SwiftUI` qua `UniFFI` trên Mobile, bridge chuyển tiếp `uthelper-py` `PyO3 >=0.27` hỗ trợ gốc Python 3.14 + `BackendPort`, cổng kiểm chứng TLS Cloudflare `HttpTransport`, `SecretStore`, quy tắc an toàn `UniFFI` `CancellationToken`/`spawn_blocking`/`panic=unwind`/16 KB ELF, bảo toàn `WebViewSessionPolicy` "Hướng A" & viewer PDF/Office không phình `pdfium`), tạo `docs/architecture/rust-migration-roadmap.md` (ánh xạ đủ 68 module `src/core/` cùng 13 `[CFG]` / 4 `[PLAT]`, invariants `F1–F19`, KPI và trigger dự phòng), và liên kết chéo trong `docs/architecture/refactoring-plan.md`. | **3003 passed, 26 skipped** (full `pytest`), `test_architecture_boundaries.py` + `test_repository_governance.py` 11/11 pass, `ruff check src tests extensions/flet_uth_quiz/src extensions/flet_uth_quiz/tests` pass |
| 2026-11-24 | `fix/android-webview-and-doc-viewer` | Fix Android/iOS InAppWebView Parity, PDF/DOCX/PPTX Viewers & Android CI Maven 429 Resilience | Khắc phục triệt để lỗi WebView và trình đọc PDF/DOCX/PPTX trên Android/iOS đạt tương đương PC (`WebView2`): bổ sung control `UthAppWebView` (`extensions/flet_uth_quiz/src/flet_uth_quiz/{__init__,app_webview}.py`, `extensions/flet_uth_quiz/flutter/flet_uth_quiz/lib/src/{extension,app_webview_control,app_webview_settings}.dart`) trên nền `flutter_inappwebview: 6.1.5` (gỡ PEP 563 `from __future__ import annotations` trên `UthAppWebView` để tương thích runtime `get_event_field_type` của Flet 0.86.5 cho toàn bộ 9 sự kiện `on_*`, bật `javaScriptEnabled`, `domStorageEnabled`, `databaseEnabled`, `thirdPartyCookiesEnabled`, `useHybridComposition`, `supportMultipleWindows`, chuẩn hóa User-Agent Chrome Mobile gỡ `; wv`/`Version/x.y` chống lỗi Microsoft `jsdisabled` & SharePoint `ERR_HTTP2_PROTOCOL_ERROR`, chỉ mở `DataChannel` truyền cookie phiên Moodle an toàn khi `_requireInitialCookies=true`, bóc tách `S.browser_fallback_url` trên redirect `intent://` chống vòng lặp tải lại, xử lý `onCreateWindow` tại chỗ kèm offstage sink trên iOS/Windows, chuyển tiếp `__UTH_MSG__:` từ viewer và lọc lỗi subframe/`ERR_ABORTED`); tích hợp backend `"inappwebview"` trong `src/gui/components/courses/embedded_webview_host.py` kèm bật `JavaScriptMode.UNRESTRICTED` trên nhánh dự phòng `flet_webview` & `src/gui/components/in_app_webview.py`; bỏ qua `/session/` loopback proxy trên `inappwebview` trong `src/gui/components/courses/webview_pane.py` để theo dõi trực tiếp `302` Moodle -> SharePoint/Drive; gắn trực tiếp mobile `PlatformView` vào `DocumentReaderView._body_host` (bỏ qua `AnimatedSwitcher` chống màn hình trắng trên GPU flagship) và thêm `"docx_host.html"` vào `_arm_viewer_watchdog` trong `src/gui/components/courses/document_reader_view.py`; đồng thời bổ sung Google Maven Central Mirror (`maven-central.storage-download.googleapis.com`) trong `extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/android/{settings,build}.gradle` và retry có giới hạn (`run_gradle_with_retry` + `org.gradle.internal.http.retry.max.attempts=5`) trong `.github/workflows/build-android.yml` chống lỗi `HTTP 429` khi tải Robolectric trên GitHub Actions. Tests mới: `extensions/flet_uth_quiz/flutter/flet_uth_quiz/test/app_webview_control_test.dart`, `extensions/flet_uth_quiz/tests/test_app_webview_contract.py`, `tests/test_android_webview_and_viewer_fixes.py`, `tests/test_chplay_packaging.py`. | **3018 passed, 26 skipped** (full `pytest` gồm `tests/`, `flet_uth_quiz`, `flet_uth_background_sync`), `ruff check src tests scripts extensions/flet_uth_quiz/src extensions/flet_uth_quiz/tests` pass, `flutter analyze --no-pub` 0 issues, `flutter test --no-pub` **44/44 passed** |
| 2026-11-24 | `fix/android-webview-and-doc-viewer` | `/security-audit` Hardening of `UthAppWebView` (`WV-01..06`, `INT-01..02`) | Khắc phục bằng TDD 8 phát hiện xác thực trên `UthAppWebView`: (1) bật `regexToCancelSubFramesLoading` trên cả chế độ trình duyệt (`quizSubframeCancelRegex`) lẫn chế độ khóa viewer (`buildLockedViewerSubframeCancelRegex`, khớp cả Dart `RegExp` và Java 21 `Pattern`) chống vượt rào subframe Android (`WV-01`); (2) tuần tự hóa nạp cookie qua `sharedMobileSessionQueue` có hủy khi `dispose`, khóa cứng cookie host-only đúng domain gốc `_initialUrl` (chặn `.edu.vn`/`.ut.edu.vn` và `;`/ký tự điều khiển trong `path`/`value`) cùng cờ một lần `!_viewerLocked && _requireInitialCookies` (`WV-02`); (3) chặn HTTPS SSRF dải IP nội bộ/loopback/link-local/CGNAT/ULA/`inet_aton` trên cả Dart & Python, bổ sung `onLoadStart` `stopLoading()`, chặn `@` và `%2e`/`%2f`/`%5c` khi khóa viewer (`WV-03`); (4) đồng bộ `EmbeddedWebViewHost._is_allowed_event_url` cho `about:blank` & `blob:` hợp lệ chống tự hủy `CoursesWebViewPane`/`DocumentReaderView` (`WV-04`); (5) bỏ qua `about:blank`/`blob:` trong `_handleCreateWindow` chống xóa trắng khung chính khi mở popup `window.open('', '_blank')` (`INT-01`); (6) giới hạn `_popupSinks <= 4` (`javaScriptEnabled: false`) và khóa cầu console `__UTH_MSG__:` chỉ khi `_viewerLocked && len <= 4096` (`WV-05`); (7) nâng `appWebViewCookieWaitTimeout` lên `10s`, tự tải lại `_initialUrl` một lần nếu cookie đến trễ và báo `abort` khi gói cookie `>32 KiB` (`WV-06`); (8) khóa `viewer_locked=True` cho cả preview HTML `/<16-hex>` (`LocalPreviewServer.register_html`) và inline `html=` (`INT-02`). File đã chạm: `extensions/flet_uth_quiz/flutter/flet_uth_quiz/lib/src/{app_webview_control,app_webview_settings}.dart`, `extensions/flet_uth_quiz/flutter/flet_uth_quiz/test/app_webview_control_test.dart`, `extensions/flet_uth_quiz/src/flet_uth_quiz/app_webview.py`, `extensions/flet_uth_quiz/tests/test_app_webview_contract.py`, `src/gui/components/courses/embedded_webview_host.py`, `tests/test_android_webview_and_viewer_fixes.py`. | **3033 passed, 26 skipped** (full `pytest`), `ruff check` 0 lỗi, `flutter analyze --no-pub` 0 issues, `flutter test --no-pub` **50/50 passed** |
| 2026-11-24 | `fix/audit-develop-release-readiness` | Deep Audit & Release-Readiness Hardening (Phases 1–3 Integration) | Hợp nhất 5 nhánh khắc phục chuyên sâu từ `develop` (`5b96c28c`): (1) Packaging/CI/LTS Updater (`fix/audit-p2-packaging-ci`: niêm phong DACL chỉ-đọc + ghim SHA-256 trước khi chạy installer nâng quyền, khôi phục phân loại lỗi mạng/tạm thời `TransientVerificationResult.is_transient`, đồng bộ `pyproject.toml`/`filelock` & CI workflows); (2) Security/Auth/Native Android (`fix/audit-p2-sec-auth-native`: cô lập trọn vẹn tài khoản trong `MoodleClient`/`PortalClient`/`config`, loại bỏ deadlock AB-BA ở `save_settings()` qua tách `_settings_save_lock`/`_settings_io_lock`, fail-closed mobile secrets + lazy recovery factory, phát hiện `HttpOnly` chuẩn RFC 6265, nhả `_session_lock` quanh HTTP I/O, ghim redirect HTTPS GitHub trong `update_checker.py`, chặn SSRF/rò rỉ token `pre_cache_description_images`, và niêm phong đồng bộ nền Android); (3) Core Domain & Concurrency (`fix/audit-p2-core-domain`: hoàn tất tách `models.py` khỏi `config` đưa nợ phụ thuộc về `0`, atomic `os.replace` + `filelock` trong `SafeFileIO`, SingleFlight preview & timeout có chặn ở `DataOrchestrator`, sửa `NotificationManager.dispatch`/điểm số Telegram & Discord/Academic Radar fallback và làm rỗng trạng thái khi đăng xuất, cô lập cổng/token `LocalPreviewServer` cho `courses` vs `thnn`); (4) UI/WebView/Docs (`fix/audit-p2-ui-webview-docs`: allowlist 23 phần mở rộng an toàn + gắn `:Zone.Identifier` khi mở file ngoài, `persist=False` khi xác thực lại ở Settings, xử lý Android Back từ gốc `Courses` về `Dashboard`, giảm khởi động nguội còn `1059.6 ms / 66.8 MB WS` so với `1382.5 ms / 115.3 MB WS` không import sớm `pymupdf`/`pypdfium2`/`httpx`); (5) Controller & Sync (`fix/audit-p2-controller-sync`: `ActivitySyncCoordinator.invalidate`, bảo toàn trạng thái `submitted` lạc quan trong `build_prefetched_dataset`, dọn phiên quiz khi đổi tài khoản kể cả khi player đang mở); cùng điều hòa tích hợp chéo (`_is_native_urlopen` cho import lười `core.update_checker`, `DEVNULL` đầy đủ stdio trên Windows ở `windows_update.py`/`harness.py`/`scripts/*`, `pytest.importorskip("flet_webview")`, kích hoạt hydrate Keychain & đăng ký secret backend khi khởi động trên iOS đồng thời chặn `_initialize_android_background()` trên iOS, và `async def _on_dismiss` await `wrapped_on_dismiss` của Flet `0.86.5` trong `_attach_modal_occlusion_release()`). | **3099 passed, 26 skipped, 0 failed** (full `pytest` gồm `tests`, `flet_uth_quiz/tests`, `flet_uth_background_sync/tests`), `test_architecture_boundaries.py` 5/5 pass (`models.py -> config == 0`), `ruff check src tests scripts extensions` 0 lỗi, 13/13 PoC kiểm chứng lại PASS |
| 2026-11-24 | `fix/audit-develop-release-readiness` | Differential Security Audit & TDD Remediation (`SEC-01..10a`, `APP-01..06`) | Kiểm chứng độc lập chéo `/security-audit` và khắc phục TDD 16 lỗi được xác nhận (bác bỏ & giữ nguyên 8 false-positive/nit): (Slice 1) ghim SHA-256 `install_helper.ps1`/`config.json`/installer qua bootstrapper `-Command` UAC nâng quyền, gỡ `DELETE\|FILE_DELETE_CHILD` khỏi DACL `handoff_dir` kèm `_unseal_and_remove_handoff_dir`, ép `SetOwner(S-1-5-32-544)` + hậu kiểm `GetOwner`/reparse point trên `ProgramData\UTHelper\{update_stage,update_status}` và tách `status_path` khỏi `handoff_dir` (`SEC-01`); nhả `_session_lock` trước `login_session()` trong `_download_session_stream()` chống deadlock AB-BA (`SEC-02`); `hydrate_secrets(..., overwrite_non_empty=False)` trong `_lazy_factory()` chống xóa trắng vault di động sau lỗi đọc tạm thời (`SEC-03`); cô lập `login_jar`/`login_opener` cục bộ trong `login_session()` (`SEC-04`), kiểm tra quiz lease & cô lập `CookieJar` trong `remove_assignment_submission()` (`SEC-08`), và khởi tạo `_cached_user_id_username = None` (`SEC-10a`); thêm `_namespace_generation` + `_cache_lock` reentrant trong `NotificationManager` chống nhiễm chéo lịch sử/cache giữa hai tài khoản (`SEC-05`); tự phục hồi JSON hỏng sau `errSecSuccess` bằng `SecItemDelete` trong `UthBackgroundSyncPlugin.swift` (`SEC-06`) và bọc `MoodleSyncWorker.syncMutex.withLock` cho `configure`/`set_credentials`/`reconcile_cached` trong `UthBackgroundSyncPlugin.kt` (`SEC-09`); nâng `filelock>=3.25.0` trên đủ 5 bảng `pyproject.toml` và thu hồi `SoftFileLock` mồ côi `>=60s` trên Mobile trong `SafeFileIO` (`SEC-07`). (Slice 2) Thêm `_thnn_generation` chặn ghi đè cache THNN khi đổi tài khoản (`APP-01`); nhả `GradeMonitor._lock` & `_course_grades_lock` khỏi mạng HTTP qua generation counter (`APP-02`); bổ sung `CourseCacheStore.generation`, `expected_generation`, `should_commit` và SingleFlight gắn generation trong `CourseCatalogService` (`APP-03`); bắt `Exception` quanh `page.loop` + kiểm tra `running_loop is loop` khi đóng phiên Flet tại `_shared.py`/`webview_pane.py`/`settings_view.py`/`document_reader_view.py` (`APP-04`); hậu kiểm token/provider/generation sau `open_session_raw()` và ghim `expected_token` trong `LocalPreviewServer` (`APP-05`); bổ sung `can_sync_provider` trong `ActivitySyncCoordinator` và guard `_has_sync_credentials()` trong `AppController._perform_data_sync` (`APP-06`). File đã chạm: `pyproject.toml`, `src/config.py`, `src/platform_utils/{windows_update,background_sync}.py`, `src/core/{client,data_orchestrator,grade_monitor,notification_manager,safe_file_io,sync_coordinator}.py`, `src/core/courses/{cache_store,catalog_service,local_preview_server,preview_cache}.py`, `src/gui/{app_controller,components/{settings_view,courses/{_shared,document_reader_view,webview_pane}}}.py`, `extensions/flet_uth_background_sync/{android/.../UthBackgroundSyncPlugin.kt,ios/Classes/UthBackgroundSyncPlugin.swift,tests/test_package_contract.py}`, `tests/{test_audit_sec_verified,test_courses_activities_and_webview,test_courses_catalog_service,test_data_orchestrator,test_grade_monitor,test_gui_app_controller,test_settings_view_state,test_sync_coordinator}.py`. | **3124 passed, 26 skipped, 0 failed** (full `pytest` gồm `tests`, `flet_uth_quiz/tests`, `flet_uth_background_sync/tests`), `test_architecture_boundaries.py` + `test_repository_governance.py` 11/11 pass, `ruff check` 0 lỗi |
| 2026-11-25 | `feature/chplay-package-and-demo` | CH Play Unified Mobile Package ID (`io.github.chouwzi.uthelper`) & Offline Reviewer Demo Sandbox (`uthelper_demo`) | Đồng bộ `[tool.flet] org = "io.github.chouwzi"` và `bundle_id` / `applicationId` = `io.github.chouwzi.uthelper` trên Android (`chplay` `.aab`, `apk_lts` `.apk`) và iOS (`.ipa`) xuyên suốt `pyproject.toml`, `core/distribution.py`, `platform_utils/android_updates.py`, `scripts/*` và `.github/workflows/*` (giữ nguyên Windows MSI `UpgradeCode`, `single_instance.py`, `MSSTORE_IDENTITY_NAME`, `com.uthelper.qa`, `com.uthelper.benchmark`, Kotlin `com.uthelper.backgroundsync`); triển khai `src/core/demo_sandbox.py` + `src/core/demo/*` thuần Python (`today`-relative fixtures, PBKDF2-HMAC-SHA256 verifier không lưu plaintext password trong `src/`, PDF/Markdown/ZIP in-memory) chặn tại ranh giới `MoodleClient` (`persist=True/False` seam-safe), `PortalClient`, `SubmissionWorkflow`, `DataOrchestrator`, `AcademicGradeService`; bổ sung GUI & native bridge guards (`background_sync.py`, `login_dialog.py`, `AppController`, `CoursesCoordinator`, `DetailView`, `submission_presenter.py`, `account_section.py`, `SettingsView`) ép `enabled=False` + `logout()` + bỏ qua Room `import_activities`/`cached_activities` trong Demo Mode, lưu bền vững + đồng bộ `_baseline_snapshot`/`on_account_login`/`_on_saved` khi đăng nhập từ `Cài đặt -> Tài khoản`, chặn `Ping Moodle`/`Kết nối Moodle` chẩn đoán khi ở phiên Demo, khóa mở WebView/Quiz trực tuyến tới `*.ut.edu.vn` bằng SnackBar giải thích (vẫn giữ `LocalPreviewServer` `127.0.0.1` và link ngoài phi-UTH), hiển thị banner tài khoản Demo trong `Cài đặt -> Tài khoản`, hợp nhất `origin/develop` (`3bedfc5`), và cập nhật `ADR 0004` + `store-distribution-submission.md` (`Play Console App access`) + `android-device-performance.md`. | Full `pytest` đạt **3186 passed, 26 skipped** (gồm `tests/`, `extensions/flet_uth_quiz/tests`, `extensions/flet_uth_background_sync/tests`), `ruff check` **All checks passed!** |
| 2026-11-25 | `swarm/remediation-integrated` | Differential Review & Zero-Trust Adversarial TDD Remediation (`SEC-C01..06`, `D-01..06`, `SEAM-01..02`, `PKG-01..04`, `DEMO-01..10`, `GATE-01`) | Khắc phục toàn diện bằng TDD và kiểm chứng đối kháng Zero-Trust trên 5 slice độc lập + commit tích hợp liên slice từ `264b750` (38 file chạm, +143 test mới): sửa khóa lưu trữ iOS PEP 730 `sys.platform == "ios"` (`SEC-C01`), bật xác minh chứng chỉ TLS `ssl.create_default_context()` + ẩn `app_password` trong `EmailNotifier` (`SEC-C02`), dọn sạch `handoff-<hex>` & `*.status.json` trên Windows mà vẫn giữ nguyên niêm phong DACL chỉ-đọc `SEC-01` trước/trong khi thực thi nâng quyền (`SEC-C04`), thu hồi alias `AndroidKeyStore` hỏng trong `AppSecretVault.readAll()` (`SEC-C06`), tắt prompt quyền thông báo iOS & khóa cầu nối đồng bộ nền trong Demo Mode (`DEMO-05`, `DEMO-06`); hợp nhất khóa `_account_state_lock` chống TOCTOU giữa `DataOrchestrator.clear_caches()` và `_sync_account_scope()` (`SEAM-01`), cô lập probe `login_session` & gỡ phụ thuộc `config` khỏi `SubmissionWorkflow` đưa nợ `core -> config` về đúng 13 module (`SEAM-02`, `DEMO-08`, `DEMO-10`), ghim HTTPS origin UTH trong `get_portal_token`/`build_autologin_url` (`SEC-C03`), dùng chung LRU PBKDF2 giới hạn 16 mục cho `PortalClient` (`DEMO-09`), chặn đọc cache khi mật khẩu rỗng / `PortalAuthenticationError` / rò rỉ mật khẩu chéo trong `AcademicGradeService` (`SEC-C05`), và phòng vệ vòng lặp đã đóng trong `ActivitySyncCoordinator`/`TodayScheduleCoordinator` (`D-03`); thêm `DetailView.reset_for_account_switch()` + chuyển tiếp `expected_account_epoch` cho cả `PaneAssignmentView` mà vẫn giữ phiên đăng nhập lại cùng danh tính qua `_sync_generation` (`D-02`), cô lập từng bước `_shutdown_for_exit` (`D-03`), chặn tràn `is_logged_in=True` khi sync thất bại (`SEAM-02`), dùng `_safe_update` & giữ nguyên ký tự mật khẩu & khóa debug kênh ngoài/thông báo điểm/di trú cache cũ trong Demo Mode (`D-01`, `D-05`, `D-06`, `DEMO-01/02/04/09/10`); khóa `should_commit` trên `put_converted_pdf` + dọn `cache/images` chống NTFS junction traversal + gia cố `is_uth_lms_url` + chuẩn hóa `webview2_account_profile_name` + token hóa chồng modal `set_global_webview_occlusion` (`D-04`, `D-05`, `DEMO-03`, `DEMO-09`); kiểm tra `signer_identity` trước khi tải trên Android (`PKG-01`) nối tới `UpdateCoordinator`/`AppController` (`MANUAL_DOWNLOAD_REQUIRED`), ghim Google Maven Central mirror cho Robolectric (`GATE-01`), cập nhật hướng dẫn `Play Console App access`/di trú iOS sideload/`ADR 0004`/`.gitignore` (`PKG-02..04`), và siết `test_architecture_boundaries.py` quét cả `__init__.py` & relative imports. | **3329 passed, 26 skipped, 0 failed** (full `pytest` gồm `tests/`, `extensions/flet_uth_background_sync/tests`, `extensions/flet_uth_quiz/tests`), `test_architecture_boundaries.py` **6/6 passed**, `ruff check` **All checks passed!** |
| 2026-11-25 | `fix/android-webview-tablet-adb-fixes` | Live Tablet ADB Root-Cause Remediation: Viewer Token Case, WebView Reload Loop, HTTP/2 Redirect Headers & Multi-Window Lifecycle | Khắc phục triệt để các nhóm lỗi xác thực trực tiếp qua `adb` + `logcat` trên Samsung Galaxy Tab S10+ (`SM-X826B`, Android 17): (1) giữ nguyên phân biệt hoa-thường của đường dẫn/token `secrets.token_urlsafe(24)` trong `decideAppWebViewNavigation` (chỉ hạ chữ thường `scheme://host:port`) sửa lỗi chặn 100% tải PDF/DOCX/PPTX lúc `t=0s`; (2) bọc `[self._body_host, self._nav_progress_host]` trong `ft.Stack(fit=EXPAND)` cố định chỉ số con `0` tại `CoursesWebViewPane` và `InAppWebViewDialog` (kèm ưu tiên `UthAppWebView` cho `InAppWebViewDialog` trên Android/iOS) chặn vòng lặp hủy/tải lại `InAppWebView` vô tận khi thanh tiến trình ẩn/hiện trên SharePoint/SSO/Moodle; (3) bảo toàn `PlatformView` và triệt tiêu lỗi `Control.applyPatch` `RangeError (Valid value range is empty: 0)` qua xoay màn hình tablet (`wide` <-> `tablet_portrait`), Samsung Pop-up View (`<600dp` `mobile`) và chuyển tab nhờ `AdaptiveNavShell.rail_slot` cố định ở chỉ số `0`, thống nhất cây cố định vĩnh viễn cho cả `_list_pane_host`/`_narrow_list_host` lẫn `_workspace_layer` + `_divider_layer` trong `CoursesTabView._root_stack` (không bao giờ đổi cha cho `_list_pane` hay `_workspace_stack`), `EmbeddedWebViewHost.suspend()` dùng `ignore_interactions` thay vì `visible=False` trên `"inappwebview"`, đồng bộ `wv.url` ngay từ `on_page_started`/đổi chế độ tối `DocumentReaderView`, loại bỏ chờ hủy 3s khi `require_initial_cookies=False` và khử trùng lặp nạp cookie đồng thời (`_cookie_sync_in_progress`); (4) gán `key` duy nhất mặc định trong `UthAppWebView.__post_init__`/`extension.dart` và bổ sung `didUpdateWidget` + `shouldNavigateOnWidgetUrlSync` + `loadData` `about:blank` `baseUrl` trong `app_webview_control.dart`; (5) bổ sung `shouldUseCleanAndroidMainFrameLoad` trong `app_webview_settings.dart`/`app_webview_control.dart` để điều hướng `GET https://` khung chính trên Android gọi `controller.loadUrl(...)` sạch không mang lại `request.getRequestHeaders()` cũ từ `InAppWebViewClientCompat.allowShouldOverrideUrlLoading` (xóa triệt để lỗi `net::ERR_HTTP2_PROTOCOL_ERROR` khi redirect liên miền `login.microsoftonline.com -> office.com` / `sharepoint.com -> officeapps.live.com`), tách `appBrowserSubframeCancelRegex` (`about:srcdoc` & `blob:https://`), bật `useOnDownloadStart: !viewerLocked` + nối `onDownloadStartRequest -> external_url`, tiếp nhận `windowId` qua offstage sink trên Android/iOS/Windows cho JS `window.open(url, '_blank')`, giới hạn `appWebViewCookieWaitTimeout = 4s` kèm kiểm tra cùng host trong `shouldReloadAfterLateCookies`, hỗ trợ `intent://...#Intent;scheme=https;...;end`, tuần tự hóa `PaneLoadingOverlay.set_progress`/`DocThemeToggle`/`PdfBatchHydrator` lên `page.loop`, nâng log lỗi WebView lên `logger.warning`, và sửa log phát hiện Android tại `src/main.py`. File đã chạm: `extensions/flet_uth_quiz/flutter/flet_uth_quiz/{lib/src/{app_webview_control,app_webview_settings,extension}.dart,test/app_webview_control_test.dart}`, `extensions/flet_uth_quiz/{src/flet_uth_quiz/app_webview.py,tests/test_app_webview_contract.py}`, `src/{main.py,gui/{app_controller.py,controllers/courses_coordinator.py,components/{in_app_webview.py,courses/{_shared,adaptive_nav,courses_tab_view,document_reader_view,embedded_webview_host,webview_pane}.py}}}`, `tests/test_android_webview_and_viewer_fixes.py`. | **3164 passed, 25 skipped, 0 failed** (full `pytest`), `ruff check` 0 lỗi, `flutter analyze --no-pub` 0 issues, `flutter test --no-pub` **57/57 passed** |
| 2026-11-25 | `fix/android-webview-tablet-adb-fixes` | Live Tablet ADB Round 2: `#fragment` `Uri.hasScheme` Fix (`docs.google.com`), Cross-Origin-Only Redirect Header Stripping, Native `zalo://`/`intent://` Handoff & `#000000` Surface Cover | Khắc phục dứt điểm lỗi đen màn hình `#000000` và treo tải trên `docs.google.com/spreadsheets/.../edit?gid=...#gid=...`, `zalo.me/g/...`, `meet.google.com` và bảo toàn trang web `zoom.us`: (1) thay `Uri.isAbsolute` (trong Dart `dart:core` là `hasScheme && !hasFragment`, làm từ chối ngầm 100% URL có `#fragment` như `#gid=...` trước khi gọi `loadUrl`) bằng `Uri.hasScheme` kèm kiểm tra `hasAuthority`/`host` trong `app_webview_settings.dart`, dùng `WebUri(..., forceToStringRawValue: true)` bảo toàn nguyên vẹn chuỗi URL ký số, thu hẹp `shouldUseCleanAndroidMainFrameLoad` chỉ áp dụng cho điều hướng `GET https://` khác miền (`currentHost != targetHost`, lùi `loadUrl` qua `Future.delayed(Duration.zero)` sau `CANCEL`) và lược bỏ `Mobile` khỏi User-Agent trên tablet `>=600dp`; (2) bổ sung `resolveExternalAppNavigation` + `isUncommittedPreDocumentExternalRedirect` + `"launch_external_intent"` đã khử độc (`ActivityAware` `activity ?: context`, `Intent.URI_INTENT_SCHEME`, `CATEGORY_BROWSABLE`, xóa `component`/`selector`/`clipData`/`extras`, chặn tự gọi `ownPackageName` và bóc trực tiếp `link`+`apn` của Firebase Dynamic Links `meet.app.goo.gl -> com.google.android.apps.tachyon`) trong `UthBackgroundSyncPlugin.{kt,swift}`, giữ `isStoreFallback = false` khi `intent://` có cả `market://` và `scheme=https` để không chặn `httpsFallbackUrl` đã tổng hợp, chỉ phát `page_ended` sau handoff khi `_hasCommittedPage` đã xác thực (không hủy sớm `_commit_watchdog` trên trang `200 OK` như `zoom.us` đang tải), cùng xử lý `market://` + chống vòng lặp tự chuyển hướng trong `resolveAndroidIntentFallbackUrl`; (3) phủ lớp `ColoredBox(color: _bgColor)` theo theme lên `SurfaceView` cho tới khi `onPageCommitVisible`/`onLoadStop` xác nhận trang thật kèm khóa `_suppressCommitUntilNextLoadStart` (xóa hẳn mảng đen `#000000`), sửa `reload()` gọi lại `_navigateInternal(_initialUrl)` khi chưa commit và cho phép `_on_webview_reload`/`_navigate_link` gắn lại `EmbeddedWebViewHost` sau thẻ ứng dụng ngoài hoặc lỗi mạng tạm thời (giữ khóa đối với URL bị chặn bảo mật, bỏ thông báo sai `"WebView2"` trên Android), bật `isInspectable: kDebugMode && !_viewerLocked`, vô hiệu hóa ban đầu `<`/`>` + thêm watchdog 18s + thẻ trạng thái/fallback ứng dụng ngoài & lỗi `inappwebview` trong `CoursesWebViewPane`, và đồng bộ parity `<`/`>` `on_history_changed` + dọn `_webview` trong `InAppWebViewDialog`. File đã chạm: `extensions/flet_uth_quiz/flutter/flet_uth_quiz/{lib/src/{app_webview_control,app_webview_settings}.dart,test/app_webview_control_test.dart}`, `extensions/flet_uth_background_sync/{flutter/flet_uth_background_sync/{android/src/{main/kotlin/com/uthelper/backgroundsync/UthBackgroundSyncPlugin.kt,test/kotlin/com/uthelper/backgroundsync/ExternalIntentSanitizerTest.kt},ios/Classes/UthBackgroundSyncPlugin.swift},tests/test_package_contract.py}`, `src/gui/components/{in_app_webview.py,courses/webview_pane.py}`, `tests/test_android_webview_and_viewer_fixes.py`. | **3166 passed, 26 skipped, 0 failed** (full `pytest`), `ruff check` 0 lỗi, `flutter analyze --no-pub` 0 issues, `flutter test --no-pub` **61/61 passed**, standalone CI Robolectric `ExternalIntentSanitizerTest` pass, kiểm chứng trực tiếp `adb` trên `SM-X826B` (`R52Y508B6XL`) |
| 2026-11-25 | `fix/android-webview-tablet-adb-fixes` | Security, Popup Sink, Dialog Lifecycle, Demo LMS Guard & Robolectric Mirror Hardening (`TAB-SEC-01`, `TAB-DEMO-02`, `TAB-DLG-03`, `TAB-POPUP-04`, `TAB-PKG-05`, `GATE-01`) | Khắc phục TDD và đồng bộ an toàn độc lập với `develop` (`3bedfc5`) lẫn hậu hợp nhất PR #136: (1) chuyển `buildSafeExternalIntent` (`UthBackgroundSyncPlugin.kt`) & `resolveExternalAppNavigation` (`app_webview_settings.dart`) sang allowlist tường minh (`https` + `market://details` + 29 scheme ứng dụng ngoài, chặn `http` cleartext/scheme lạ, giới hạn `intent://` chỉ trên Android), kiểm tra chặt public HTTPS host không có userinfo/loopback/RFC1918/IPv6 nội bộ trên cả `dataUri` lẫn `innerUri` của Firebase Dynamic Link, chặn package trình duyệt/hệ thống trên `scheme=https`, và khởi tạo mới hoàn toàn `Intent(Intent.ACTION_VIEW, cleanUri)` không giữ lại `type`/`categories`/`identifier` từ `Intent.parseUri` (`TAB-SEC-01`, `TAB-PKG-05`); (2) khóa điều hướng giữa phiên tới `*.ut.edu.vn` và ngắt `cookie_provider` trong Demo Mode xuyên suốt `EmbeddedWebViewHost`, `WindowsWebView2Dock`, `UthAppWebView` (`block_uth_lms`), `CoursesWebViewPane` và `InAppWebViewDialog` kèm fallback độc lập an toàn khi `core.demo_sandbox` chưa hợp nhất (`TAB-DEMO-02`); (3) gom `_cleanup_on_close()` lũy đẳng cho cả `close()` và `AlertDialog.on_dismiss` trong `InAppWebViewDialog`, giải phóng `_embedded_host` và ghép cặp `set_global_webview_occlusion("modal_dialog", ...)` tương thích cả chữ ký 2 tham số lẫn `token=` (`TAB-DLG-03`); (4) bỏ qua `about:blank` khởi tạo trên child `WebViewTransport` của `_buildPopupSink` chống hủy sớm cửa sổ `window.open` trì hoãn trên Android (`TAB-POPUP-04`); (5) ghim Google Maven Central mirror cho Robolectric trong `build.gradle` và bổ sung `PosixSafeFileProviderShadow` trong `ApkUpdateInstallerFlowTest.kt` (`GATE-01`). | `pytest` + `ruff check` + `flutter analyze/test --no-pub` **100% pass (0 lỗi)** |
| 2026-11-26 | `fix/webview-auto-login-session` | PR #134 Multi-Site WebView Auto-Auth, `1ce5fbd` Integration & Zero-Trust Remediation (`SEC-134-01..05`, `BUG-134-01..04`) | Hợp nhất `--no-ff` với `origin/develop` (`1ce5fbd`) bảo toàn 100% kiểm soát bảo mật/giao diện của PR #135/#136/#138 và khắc phục TDD toàn bộ lỗi liên miền trên `courses.ut.edu.vn` (`elearning.ut.edu.vn`), `thnn.ut.edu.vn`, `portal.ut.edu.vn`: (1) xóa khóa ngoài `_session_lock` trong `webview_auth.py`, tách toàn bộ probe mạng (`<= 2.5s`) và `login_session(force=True)` ra ngoài `_session_lock` kèm TLS `ajax_no_auto_login`/`ajax_expected_gen`/`last_cookie_export_error`, nạp trước bất đồng bộ `cookie_provider` + `init_script_provider` ngoài luồng STA trên `WindowsWebView2Dock` và thay toàn bộ `asyncio.run()` bằng `marshal_to_ui` (`BUG-134-02`); (2) bổ sung hỗ trợ đầy đủ trên Android/iOS `UthAppWebView` (`inappwebview`): `UserScript` `AT_DOCUMENT_START` (`forMainFrameOnly: true`) khóa cứng origin `https://portal.ut.edu.vn` (cả Dart `allowedOriginRules` lẫn JS `window.top === window && window.location.origin`), `AppWebViewAuthScriptTracker` chống `onLoadStop` cũ xóa sớm script, cùng `bootstrap_cookies`/`apply_auth_and_navigate` qua `DataChannel` riêng tuần tự hóa trên `sharedMobileSessionQueue` (`BUG-134-01`); (3) gắn rào `_account_epoch` dùng chung + `_committed_webview_credentials` + `_invalidate_active_webviews_before_credential_mutation` trước khi ghi `settings`, thêm `_clear_generation` trên `PortalClient` tương thích đồng bộ nền cùng tài khoản, và dọn `WKWebsiteDataStore` trên macOS qua `UthQuizSessionCleaner` + `flet_webview` (`SEC-134-01`); (4) chặn tuyệt đối gọi mạng ở `uthelper_demo` (`SEC-134-02`), chỉ xuất cookie host-only `domain_specified=False` & chuẩn hóa `elearning -> courses` (`SEC-134-03`, `BUG-134-04`), ghim chặt `https://*.ut.edu.vn` trên `PortalClient` & giữ `"http://"` trong `prevent_links` (`SEC-134-04`), bổ sung `can_authenticate_html_session()` cho SSO `courses`/`thnn` và xóa ngay JWT khi gặp HTTP `401/403` (`SEC-134-05`). File đã chạm: `src/core/{client,portal_client,quiz_web_session,webview_auth}.py`, `src/gui/{app_controller,controllers/courses_coordinator,components/{in_app_webview,courses/{embedded_webview_host,webview_pane}}}.py`, `extensions/flet_uth_quiz/{src/flet_uth_quiz/app_webview.py,flutter/flet_uth_quiz/{lib/src/{app_webview_control,app_webview_settings,quiz_session_cleaner}.dart,test/app_webview_control_test.dart},tests/test_app_webview_contract.py}`, `docs/archive/implementation-plans/2026-11-24-webview-auto-login-session.md`, `tests/{test_portal_client,test_pr134_core_remediation,test_pr134_gui_mobile_remediation,test_webview_auth_service,test_webview_auto_login_integration,test_webview_moodle_session_cookies}.py`. | **3444 passed, 26 skipped, 0 failed** (full `pytest`), `test_architecture_boundaries.py` + `test_repository_governance.py` **12/12 pass**, `ruff check` 0 lỗi, `flutter analyze --no-pub` 0 issues, `flutter test --no-pub` **65/65 passed**, Live PC Flet `0.86.5` smoke pass |
| 2026-11-26 | `fix/pre-store-release-2.6.0` | Pre-Store Release Audit Remediation, SemVer `v2.6.0` Bump & Settings Credits UI (`MSIX-DBG-01`, `MOB-PIPELINE-01/02`, `WIN-EXIT-01`, `SEC-PC-01`, `MOB-SEC-01`, `WIN-PDF-12S`, `BUG-PC-02/03`, `MOB-WEBVIEW-01`, `UI-COPY-01`, `MOB-PRIVACY-01`) | Hợp nhất 5 nhánh khắc phục Zero-Trust, đồng bộ UI `v2.6.0` + trang `Giới thiệu` và chuẩn hóa SemVer `2.5.0 -> 2.6.0` (`build_number = 2006000`, MSIX `2.6.0.0`, `docs/releases/2.6.0.md`, `README.md`, `ADR 0004`, `windows-packaging.md`, `store-distribution-submission.md`): (1) loại bỏ `DLLs/*_d.pyd`, `DLLs/*_d.dll`, `**/*.pdb`, `DLLs/tcl*.dll`, `DLLs/tk*.dll` trong `prepare_windows_bundle.py` (kèm tự động đồng bộ `app/assets/release-version` từ `pyproject.toml` ở cả `prepare_windows_bundle.py` và `quiz_client_bootstrap.py`) và bổ sung bộ quét PE import/delay-import fail-closed chống debug CRT (`VCRUNTIME140*D.dll`, `ucrtbased.dll`, `msvcp140*d.dll`, `python*_d.dll`) trong `verify_windows_bundle.py` (`MSIX-DBG-01`); (2) nối `display_name`/`publisher_display_name` (`vars.MSSTORE_DISPLAY_NAME`/`MSSTORE_PUBLISHER_DISPLAY_NAME`, mặc định `"UTHelper"`) trong `build-msstore.yml` + `package_msix.ps1`/`verify_msix_release.ps1`, bổ sung `~/.gradle/init.d/maven-central-mirror.gradle` + `GRADLE_OPTS` HTTP retry trong `build-android.yml` chống `HTTP 429` Maven Central, và thay trampoline `flet.exe` bằng `Invoke-FletCliBuild` dọn `PYTHONHOME`/`UV_INTERNAL__PYTHONHOME`/`PYTHONPATH` trong `build_android.ps1` (`MOB-PIPELINE-01/02`); (3) thêm `[tool.flet.windows.app] hide_window_on_start = true`, Win32 early hide-guard, rào `prevent_close` trước khi hiện splash, `_safe_embedded_destroy` + `_terminate_embedded_windows_process(0)` và tách mutex `msstore` vs `stable` trong `src/main.py` kèm `WaitForExit()` + lọc `FLUTTER_RUNNER_WIN32_WINDOW` trong `test_windows_single_instance_e2e.ps1` triệt tiêu lỗi thoát `0xC0000005` (`WIN-EXIT-01`); (4) bổ sung `MOODLE_WS_TOKEN_USERNAME` (kèm backfill di trú đơn người dùng), rào `_session_generation` + username hoạt động trong `MoodleClient._get_ws_token()` và nhánh retry `invalidtoken` của `call_ws_api()`, bắt buộc `UTH_USERNAME` khớp chủ token ở `AppController._has_sync_credentials()`, và xóa secret bền vững qua `clear_persisted_secrets()` khi `Reset Settings` (`SEC-PC-01`, `SEC-PC-04`); (5) bắt `ProviderException` cùng `GeneralSecurityException` với `wipeCorruptedVaultFile` + retry tạo khóa mới 1 lần `encryptWithKeyRecovery` trong `CredentialVault.kt` (`MOB-SEC-01`); (6) tách `_expects_viewer_ready_message` và `_is_raw_loopback_item_url` trong `embedded_webview_host.py` bỏ chờ `12.0s` trên PDF gốc `/<16-hex>` mà vẫn giữ khóa điều hướng `_is_viewer_locked()` (`WIN-PDF-12S`); (7) chặn ghi vào `FLET_ASSETS_DIR` chỉ-đọc ở `ensure_image_in_assets` + mở allowlist canonical `_USER_DATA_DIR/cache/images/<64hex>.<ext>` trong `_sanitize_markdown_url`, và giữ overlay `CoursesTabView` ở trạng thái `suspend()` khi tab đang ẩn (`BUG-PC-02/03`); (8) bật `useOnRenderProcessGone: true` + xử lý `onRenderProcessGone` theo định danh `platform` controller và `_webViewGeneration` trên toàn bộ 5 điểm gắn `InAppWebView` ở `app_webview_control.dart` & `quiz_player_control.dart` (`MOB-WEBVIEW-01`); (9) chuẩn hóa mô tả hệ thống đa nền tảng + nhãn phiên bản `v2.6.0` ở `settings_view.py`/`system_section.py`, bổ sung pill `UTHelper v2.6.0 · Giới thiệu` dưới chân Hub mở trang `credits_section.py` (tôn vinh Tác giả chính `Nguyễn Trần Đình Chương (@Chouwzi)` và đóng góp cộng đồng `@Baong123`, `@nguyen2006-dev`, `@ThienNguyen0210` qua cả 9 chủ đề Sáng/Tối mà giữ nguyên lưới 4×2 8 thẻ) (`UI-COPY-01`), cùng `portal.ut.edu.vn`, Play Data Safety Sentry `Required (opt-out)` và tài khoản `uthelper_demo`/`UTH-Review-2026!` trong `PRIVACY.md` & `store-distribution-submission.md` (`MOB-PRIVACY-01`). | **3512 passed, 26 skipped, 0 failed** (full `pytest` gồm `tests/`, `flet_uth_background_sync/tests`, `flet_uth_quiz/tests`), `test_architecture_boundaries.py` + `test_repository_governance.py` **12/12 pass**, `ruff check` 0 lỗi, `flutter analyze --no-pub` 0 issues, `flutter test --no-pub` **67/67 passed**, Gradle `apk_lts` `39/39` & `chplay` `18/18` pass, Windows `6/6` `WM_CLOSE`/handoff `rc=0` + `5/5` E2E pass |
| 2026-11-27 | `hotfix/2.6.2` | Hotfix Knockout-Group Blank PDFs, Legacy PPTX Bullets/Line-Height & Mobile Slide Scroll Latency | Khắc phục triệt để 3 lỗi trình đọc tài liệu thực tế: (1) định tuyến toàn bộ PDF độc lập, PDF trong tệp nén và PDF chuyển đổi từ Office trên Windows Desktop sang trình xem offline `pdf_host.html` (`pdfjs-dist@4.10.38`) trong `src/gui/controllers/courses_coordinator.py` thay vì plugin PDF gốc của Edge/WebView2 bị lỗi vẽ trắng 100% trên PDF có Knockout Transparency Group (`/Group /K true` xuất từ LibreOffice Impress như `Chương 5. Quản Lý Chất Lượng.pdf`), đồng thời mở khóa nút Chế độ đọc tối cho PDF trên Desktop; (2) ánh xạ bảng mã ký tự đầu dòng `Wingdings*`/`Symbol`/`Webdings`/PUA (`n`/`\uf06e` -> `■`, `\uf0b7` -> `•`, v.v.) sang Unicode chuẩn ở cả Tier A (`src/assets/office_viewer/pptx_host.js`) và Tier B (`src/core/courses/document_converter.py`), bổ sung đo văn bản 2D `OffscreenCanvas` (`measureText`) trong `src/assets/office_viewer/pptx_worker.js`, chuẩn hóa `line-height >= 1.26` + `overflow: visible` cho đoạn văn tiếng Việt có dấu chồng, và ẩn khung nháp `[data-pptx-fallback="graphicFrame"]` trống trên các slide `.ppt -> .pptx` cũ (`7_QL_Rui_ro.pptx`); (3) tối ưu tốc độ cuộn/chuyển trang trên điện thoại bằng cách hủy ngay `renderTask` đang chạy của các trang đã cuộn qua (`cancelDistantInflightRenders`), tính trang hiện hành theo phần diện tích hiển thị thật (`pickBestVisiblePage`), bỏ `{ alpha: false }` tô nền trắng tường minh, bật `disableAutoFetch: false` + `rangeChunkSize: 524288` trong `src/assets/pdf_viewer/{pdf_host.js,pdf_viewer.css}`, kết hợp prewarm nền 64 slide theo macrotask + vuốt ngang chuyển slide trong `pptx_worker.js`/`pptx_host.js` và nâng watchdog lên `26.0s` trong `src/gui/components/courses/document_reader_view.py`. Tests mới: `tests/test_hotfix_pdf_pptx_viewer.py`. | **3448 passed, 26 skipped, 0 failed** (full `pytest`), `ruff check src tests` **All checks passed!** |

---

## 3. Baseline Kiến trúc Sau Audit 2026-07-01

### Kết quả kiểm chứng

*   `python -m pytest tests -q --tb=short`: **296 passed, 22 skipped, 5 warnings**.
*   `ruff check src`: **13 lỗi**, chủ yếu unused imports và unused local variable.
*   `src`: 59 file Python, 14.621 dòng.
*   `tests`: 29 file Python, 3.930 dòng.

### Kết quả sau Phase 0

*   `python -m pytest tests -q --tb=short`: **300 passed, 22 skipped, 5 warnings**.
*   `ruff check src tests`: **pass**.
*   Đã tạo `docs/adr/0001-refactoring-boundaries.md`.
*   Đã tạo `tests/test_architecture_boundaries.py` để ngăn dependency xấu mới trong khi xử lý dần nợ hiện hữu.

### Kết quả sau Phase 1

*   `python -m pytest tests -q --tb=short`: **311 passed, 22 skipped, 5 warnings**.
*   `ruff check src tests`: **pass**.
*   Đã tạo `src/core/use_cases/submission_workflow.py` và `tests/test_submission_workflow.py`.
*   `SubmissionWorkflow` đã có DTO và được inject từ `AppController`.
*   `DetailView` không còn import trực tiếp `core.ws_functions` hoặc tự tạo implementation workflow; test kiến trúc đã cập nhật allowlist tương ứng.

### Kết quả sau Phase 2/3 hoàn tất

*   `python -m pytest tests -q --tb=short`: **322 passed, 22 skipped, 5 warnings**.
*   `ruff check src tests`: **pass**.
*   Đã tạo `src/core/use_cases/grade_refresh.py`, `tests/test_grade_refresh_service.py`, `tests/test_moodle_service.py`.
*   Đã tạo `src/gui/controllers/refresh_coordinator.py`, `tests/test_refresh_coordinator.py`.
*   Đã tạo `tests/test_data_orchestrator_service_boundary.py` để khóa hướng phụ thuộc mới của `DataOrchestrator`.
*   Đã tạo `tests/test_grade_monitor_service_boundary.py` và cập nhật `tests/test_architecture_boundaries.py` để khóa rule: chỉ `core.moodle_service` được import adapter `core.ws_functions`.
*   `AppController` không còn import `from core import ws_functions`; các phần grade/unread badge/cache clearing đã đi qua `MoodleService`/`GradeRefreshService`.
*   `AppController._load_data_async` còn 86 dòng và không còn tự chứa thuật toán merge cache chi tiết, smart merge trạng thái nộp bài, sort urgency/deadline, precompute hot fields, progress status, notifier dispatch, post-refresh scheduling.
*   `DataOrchestrator`, `GradeMonitor`, `SubmissionWorkflow` đã đi qua `MoodleService` cho các thao tác Moodle thay vì import/call raw `ws_functions`.
*   Architecture allowlist không còn nợ `gui -> core.ws_functions/core package import`.

### Phát hiện chính

1.  `AppController`, `SettingsView`, `DetailView` vẫn là các điểm tập trung trách nhiệm lớn nhất.
2.  `DetailView` còn trực tiếp xử lý workflow Moodle submit/upload/re-upload/delete metadata; nên trích sang use case/service.
3.  `MoodleService` hiện là boundary chính cho Moodle WS; `ws_functions` được giữ như adapter thấp tầng phía sau service.
4.  `models.py` còn phụ thuộc `config.settings` để tính urgency; nên chuyển sang policy inject được.
5.  `.agents/AGENTS.md` cũ trỏ tới đường dẫn ngoài repo; đã cập nhật để dùng `docs/architecture/refactoring-plan.md` làm nguồn sự thật.

### Ưu tiên refactor tiếp theo

1.  Phase 4: cleanup `SettingsView` và debug panel.
2.  Phase 5: tách `DataOrchestrator._merge_all_assignments` thành mapper/policy test được.
3.  Phase 6: tách `AppState`, `UpdateController` và background task lifecycle còn lại khỏi `AppController`.
# 2026-07-19 - Activity notification core and Android scheduling

- Added pure notification DTO/policy contracts for Moodle activities, stable
  notification IDs, milestones, DND, submission filtering, and desired native
  schedules.
- Converted `NotificationManager.dispatch` and grade dispatch to async typed
  results; synchronous Windows/integration channels now run off the Flet event
  loop.
- Fixed `flet-android-notifications` calls to use awaited APIs and
  `notification_id`; pinned the Android extension to 0.9.0.
- Added Android schedule reconciliation with persisted state, deadline-change
  rescheduling, and removal cancellation.
- Removed the Moodle unread badge call from the activity refresh path and made
  background refresh independent of the visible dashboard.
- Validation: `ruff check src tests` passed; 51 targeted tests passed.

# 2026-07-19 - Signed release updater and truthful background capability

- Replaced extension-based GitHub asset selection with typed, platform-aware
  release metadata and semantic version comparison.
- Added atomic size/SHA-256 verification for update downloads and made
  `pyproject.toml` the runtime version source.
- Added a tag-only release pipeline for signed APK/MSIX artifacts, a generated
  release manifest, and a stable Windows AppInstaller document on GitHub Pages.
- Removed the ZIP/batch Windows updater and Python/pyjnius Android installer.
- Removed the Moodle unread-notification badge and the Android periodic
  notification that claimed to poll deadlines without fetching activity data.
- Added ADR 0003 for the signing/update boundary and the explicit WorkManager
  capability gap.
- Validation: `ruff check src tests` passed; full suite reached **338 passed,
  22 skipped**.

# 2026-07-19 - Native notification delivery hardening

- Immediate Android notifications now use the same stable
  `activity + milestone` identifier as scheduled reminders and carry the
  activity URL as their native tap payload.
- Android notification taps and single-activity Windows toast clicks open the
  exact Moodle activity URL.
- Notification milestones are cached only when a notifier explicitly returns
  a successful delivery confirmation; log-only or partial-failure mobile runs
  no longer advance the cache.

# 2026-07-19 - Windows reminder scheduler and release artifact gates

- Added a durable tray/autostart-owned Windows reminder scheduler so known
  milestones can fire without waiting for the next Moodle network poll.
- Windows reconciliation now persists pending reminders, reschedules changed
  deadlines, cancels removed activities, retries failed toast delivery, and
  exposes pending/delivery/error diagnostics.
- Release CI now rejects ambiguous APK outputs, verifies the final packaged
  Android manifest/version/signing certificate, validates MSIX identity and
  AppInstaller metadata, pins signing certificate fingerprints, and requires
  RFC3161 timestamped Windows signatures.
- Targeted validation: 10 scheduler/release/diagnostics tests passed; Ruff and
  workflow YAML parsing passed. A pre-existing milestone expectation in the
  wider manager test is being migrated concurrently from hours to minutes.

# 2026-08-03 - Stable Flet Windows startup and truthful autostart

- Root-caused the immediate packaged-app crash to recursive deletion of Flet
  0.86 compiled `.pyc` runtime files, including `Lib/encodings`; removed the
  unsafe cleanup and added a fail-closed bundle verifier.
- Pinned the matching Flet core/CLI/desktop toolchain to 0.86.5 and require the
  Python runtime, encodings, compiled app, Flutter DLL, WinRT ApplicationModel
  projection, and byte-identical autostart runner before packaging.
- Flet 0.86.5 does not start embedded Python when its production runner receives
  desktop CLI arguments. Packaged/Inno/MSIX autostart therefore targets
  `UTHelperAutostart.exe` without arguments; only source development retains
  `pythonw main.py --autostart`.
- Windows autostart now reads back real HKCU Run or MSIX StartupTask state and
  reports user/policy rejection instead of persisting false success. The Settings
  UI reconciles OS state and scopes the hidden-window preference to autostart.
- Hidden startup is allowed only after the tray reports readiness; tray failure
  keeps the main window visible, preventing an invisible orphan process.
- Inno installation is per-user, cleanup is limited to the current and legacy
  Run value names, and the installed-bundle E2E uses bounded install/uninstall
  processes with exact PID cleanup.
- Local artifact gates passed for a clean Flet bundle, direct and installed
  manual/visible-autostart/hidden-autostart probes, Inno compile/install/uninstall,
  and Windows SDK MSIX pack/unpack validation.

# 2026-08-04 - Verified Moodle submission file state machine

- Replaced Boolean submission mutations with fresh typed snapshots, optimistic
  fingerprint checks, exact desired-set rebuilds, structured outcomes, and
  authoritative post-save/finalization verification.
- Added assignment permission/constraint gates, bounded file materialization,
  retained-file size checks, tracked pre-save draft cleanup, online-text
  preservation, and explicit draft/final statement transitions.
- Kept the existing submission GUI adapters until the server-driven UI migration.
- Validation: 112 targeted tests passed; full suite reached **488 passed,
  22 skipped**; `ruff check src tests` passed.

# 2026-08-04 - Stateful Moodle 4.3 submission protocol coverage

- Added an in-process Moodle 4.3 fake covering assignment/status reads, draft
  allocation and uploads, exact-set saves, tracked draft cleanup, downloads,
  and statement-aware finalization without network access or credentials.
- Exercised the public `SubmissionWorkflow` across first submissions, append,
  replace, remove/clear, rename/path moves, duplicate rejection, stale snapshot
  aborts, and draft-to-submitted transitions.
- Validation: 141 submission-focused tests passed; full suite reached **531
  passed, 22 skipped**; `ruff check src tests` passed.

# 2026-08-04 - Live-safe Moodle submission verification boundary

- `SubmissionWorkflow` owns assignment-file state transitions. Callers provide an
  immutable `SubmissionSnapshot` fingerprint plus a `FileMutationIntent`; the
  workflow reloads server state, builds the exact desired set, saves it, and
  returns only freshly verified server truth.
- Draft transport remains below that state machine. An allocated, unlinked draft
  item may be tested independently with uniquely synthetic upload/list/delete
  operations, but it must never call assignment save or finalization.
- The opt-in production probe may save and clear one generated file only on a
  freshly `new`, empty, editable, unlocked, ungraded, file-enabled draft
  assignment at least seven days before its due/cutoff boundary. Cleanup repeats
  only the same exact clear after another safe-state check. Moodle cannot remove
  the resulting empty submission record, so that residual is reported explicitly.
- Normal test runs skip live probes. Operators must use existing environment or
  secure app authentication and the documented external 180-second timeout; no
  credentials, tokens, authenticated URLs, assignment identities, or file content
  belong in test output or committed artifacts.
- Live authentication is isolated from application state. A paired
  `UTH_TEST_USER`/`UTH_TEST_PASS` login always takes precedence over cached app
  tokens and keeps the acquired token in memory only. Without that pair, the
  harness accepts only the token read directly from secure keyring and verifies
  its site-info username against the configured account identity; plaintext JSON
  fallback is never eligible for an assignment mutation.
- The snapshot fingerprint now covers online-text content by hash, draft/file
  plugin modes and limits, team mode, opening/due/cutoff boundaries, permissions,
  status, and remote identities. A caller-supplied workflow safety guard evaluates
  that freshly reloaded snapshot before any download, draft allocation, upload, or
  save, closing the live precheck-to-mutation drift window.

# 2026-08-04 - Submission provenance final-review hardening

- Empty secure-setting values now delete their keyring entries idempotently, so
  clearing a Moodle token/origin during an account, credential, site, or logout
  transition cannot be undone by the next process restart.
- The opt-in live submission harness resolves the configured Moodle base through
  the trusted-site allow-list, requires the secure token's stored issuer origin to
  match it before any request, and binds the isolated client to that verified
  origin for every subsequent call.
- Detail submission snapshot loads reserve both load and view generations at the
  synchronous scheduling boundary. An older queued coroutine therefore cannot
  start after a newer request and adopt the newer generation while carrying stale
  prefetched status.
- Validation: 90 focused tests passed with 2 opt-in live tests skipped; the full
  suite passed with **732 passed, 24 skipped**; `ruff check src tests` passed.

# 2026-08-04 - Deterministic Settings and explicit diagnostics consent

- Settings UI state now crosses one immutable `SettingsFormSnapshot` boundary in
  both directions. Dirty state compares the current normalized snapshot only to
  the last successfully loaded or saved baseline, so merely opening and closing
  Settings does not produce a save prompt.
- Automatic update checks are represented by an explicit cross-platform switch
  whose default is enabled. Its wording promises checking only; installing and
  restarting still require confirmation in the update coordinator.
- Crash-reporting consent is a three-state value (`not_asked`, `enabled`, or
  `disabled`). The first-run dialog performs no diagnostics/network work, offers
  a visible `Để sau` deferral, and considers a choice decided only after
  `save_settings()` succeeds.
- Settings persistence snapshots secure values, applies keyring mutations, and
  commits JSON exactly once. A secret or JSON failure compensates all prior
  keyring mutations before reporting failure, while the UI restores the complete
  in-memory snapshot and Moodle provenance.
- Windows autostart reconciliation rebases only its OS-owned snapshot field, so
  opening Settings cannot create a false dirty prompt or mask concurrent user
  edits. If a later settings commit fails, the OS autostart change is compensated
  back to its previously confirmed state.
- Validation: 88 Settings/autostart-focused tests passed; the full suite passed
  with **810 passed, 24 skipped**; `ruff check src tests` passed.

# 2026-08-04 - Transactional Settings initialization

- Opening Settings now awaits one generation-owned initialization transaction
  before changing view visibility. Persisted settings are snapshotted first;
  the Windows autostart read is bounded to 2.0 seconds; controls and the clean
  baseline are committed together only if that generation is still current.
- A confirmed Windows state overrides only the form snapshot's autostart field.
  An unconfirmed or timed-out read preserves the persisted value, disables the
  control, and presents a retry warning without mutating global settings or
  making the form dirty.
- Closing Settings or disconnecting invalidates the active load immediately.
  A late coroutine cannot mutate controls, status, baseline, or visibility, and
  ViewManager suppresses a stale pending show after either close or disconnect.
- Validation: 22 task-focused tests and 105 Settings/config/activation regression
  tests passed; focused Ruff and `git diff --check` passed.

# 2026-08-04 - Verified Settings save and discard baseline

- Settings save now captures one normalized draft and bounds a requested Windows
  autostart mutation to 2.0 seconds. A rejected or timed-out mutation restores
  only the autostart field to the confirmed/baseline state; every unrelated valid
  field is still persisted and becomes the clean visible baseline.
- A durable persistence failure keeps the previous baseline and Settings view
  open. If Windows autostart had already changed, a separately bounded
  compensation attempts to restore the previous OS state before reporting the
  failure.
- A timed-out or otherwise unconfirmed Windows mutation is never interpreted as
  the old value. Settings performs a separately bounded readback; only a
  confirmed requested state is accepted. Every other result ends with a bounded
  compensation request for the baseline, and unresolved mutation uncertainty is
  carried into persistence-failure recovery.
- Successful persistence reapplies the normalized snapshot to every control,
  updates the theme/always-on-top state, rebases dirty detection, and invokes the
  saved callback once. Discard likewise restores every control and secret field
  from the immutable baseline before reapplying the baseline theme and closing;
  secret values are never emitted to diagnostics.
- Invalid numeric or color input counts as dirty without logging the supplied
  value, so Back still opens the discard flow and can restore the valid baseline.
- Validation: 56 Settings/autostart/notification/config tests passed; the full
  suite passed with **827 passed, 24 skipped**; `ruff check src tests` and
  `git diff --check` passed.

# 2026-08-04 - Real Windows activation integration boundary

- The real pywin32 adapter now reads `ERROR_ALREADY_EXISTS` from `winerror`;
  using the absent `win32con` member previously forced every packaged Windows
  bootstrap into the sanitized fail-open path after creating its mutex.
- A randomized production-style namespace integration test exercises real named
  mutex/events with separate adapters. It verifies manual SHOW delivery and
  readiness acknowledgement, silent autostart secondaries, bounded broker close,
  immediate namespace reuse, and protected DACLs containing exactly the current
  user and `SYSTEM` on every named object.
- The focused packaged harness isolates `%APPDATA%` and `%LOCALAPPDATA%` beneath
  a unique system-temp directory. It covers hidden alias startup, manual reveal,
  silent alias reuse, four concurrent manual launches, and primary replacement.
  All waits use numeric deadlines; cleanup can terminate only recorded owned
  PIDs and removes the profile only after resolving it beneath the temp root.
- The bundle harness delegates to the focused scenarios and rejects the
  `single_instance_fail_open` marker from the two known packaged log files.
- Validation: 33 single-instance/integration/release-hardening tests passed;
  `ruff check src tests`, PowerShell parser validation, and `git diff --check`
  passed. PSScriptAnalyzer and a verified packaged bundle were unavailable, so
  those two gates were not reported as passed.

# 2026-08-04 - Windows activation and Settings state invariants

## Ownership and activation boundary

- Desktop startup calls the Windows single-instance bootstrap before importing
  or starting Flet. Web mode and non-Windows platforms bypass Win32 ownership.
  The production namespace is scoped to application identity, release channel,
  current Windows user SID, and packaged/development mode; development and
  packaged instances therefore cannot claim each other's namespace.
- The three kernel-object names contain only `Local\\UTHelper-`, a SHA-256
  digest of length-prefixed identity components, and a fixed role suffix. Raw
  usernames, SIDs, paths, credentials, tokens, and settings never enter an
  object name. Every named mutex/event receives a protected DACL granting only
  the current user and `SYSTEM` the synchronization rights required by the
  broker.
- Ownership uses a named mutex. SHOW delivery uses a named auto-reset event;
  readiness uses a named manual-reset event which becomes signaled only after
  the primary receiver is bound; teardown resets readiness. Receiver shutdown
  uses an unnamed event. A manual secondary signals SHOW and exits; an
  autostart/StartupApproved-alias secondary exits silently. A failed handoff
  retries ownership exactly once, becoming a visible primary only if that retry
  succeeds.
- Callback direction is strictly Win32 receiver -> plain callback ->
  `WindowActivator.request_show()` -> `page.run_task(WindowActivator.show)`.
  Only `WindowActivator.show()` touches Flet: it sets `visible=True`,
  `minimized=False`, and `focused=True`, calls `page.update()`, then awaits
  `page.window.to_front()`. Tray Open follows the same path. An accepted SHOW
  prevents later startup-minimized policy from hiding the window again.
- Unexpected Win32 initialization failures fail open as a visible primary and
  emit only the sanitized `single_instance_fail_open` diagnostic. Packaged
  smoke verification treats that marker as a failure rather than accepting a
  degraded single-instance result.

## Numeric timeout contract

- Secondary readiness acknowledgement: at most **1.5 seconds**; non-finite or
  oversized inputs are clamped to that maximum.
- Receiver wait on `(shutdown, activation)`: at most **250 ms** per iteration.
- Broker close: default and production call bound of **1.0 second**. A `True`
  result certifies receiver shutdown, handle cleanup, and no later callback; a
  `False` result reports an already-admitted callback may still finish while no
  new activation is admitted.
- Settings autostart load, requested mutation, uncertain-result readback,
  baseline compensation, and persistence-failure rollback each have their own
  **2.0-second** `asyncio.wait_for` bound.
- The packaged activation harness defaults to **5 seconds** for a child process
  to exit and **10 seconds** for a window state, polls every **100 ms**, and
  gives only owned PIDs **3 seconds** for graceful cleanup plus **3 seconds**
  after forced cleanup. Its parameter validation caps process/window deadlines
  at **60 seconds**.
- The full regression recipe below has an independent **600-second** outer
  PowerShell job timeout. No verification command relies on an unbounded process
  wait.

## Immutable Settings baseline

- `SettingsFormSnapshot` is the sole normalized form boundary. Its members are:
  `theme`; all critical/warning/safe/quiz/assignment/attendance/open/other
  colors; UTH username and password; always-on-top; submitted and graded
  inclusion; start-with-Windows, start-minimized, and minimize-to-tray;
  automatic-update checking; three-state crash-reporting consent; Android
  background checking; Gmail enable/address/app-password; Discord
  enable/webhook; Telegram enable/bot-token/chat-id; debug mode; refresh
  interval; fetch-month count; urgency critical/warning/opening thresholds;
  prefetch workers; DND enable/start/end; submitted-notification filtering;
  notification profile, types, milestones, and muted courses. Password, app
  password, webhook, and bot-token fields use `repr=False`; list/tuple
  conversion occurs only at the snapshot/config boundary.
- A Settings load first captures persisted state, then performs the bounded OS
  autostart read. Controls and the clean baseline commit together only if the
  load generation is still current. Closing, navigating away, or disconnecting
  invalidates the generation; late work cannot change controls, status,
  visibility, global settings, or baseline. An unconfirmed OS read preserves the
  persisted autostart value, disables that control, and shows a retry warning
  without making the form dirty.
- Dirty state is normalized current snapshot != last successful load/save
  snapshot. A successful save reapplies the persisted normalized snapshot to
  every control and rebases only after durable persistence. Discard restores all
  controls, including secret fields and theme, from the immutable baseline.
- Autostart is an OS-owned field. A rejected or timed-out change does not discard
  unrelated valid settings: bounded readback accepts only a confirmed requested
  state; otherwise bounded compensation targets the prior baseline, the
  confirmed/baseline autostart value is used, and the other fields are persisted
  and rebased. If durable settings persistence fails after an OS change, the
  previous baseline remains authoritative and a separately bounded compensation
  attempts to restore the prior OS state.

## Reproducible verification on 2026-08-04

Run from the repository worktree with
`PYTHONPATH=src;extensions/flet_uth_background_sync/src`:

```powershell
$job = Start-Job { Set-Location '<worktree>'; $env:PYTHONPATH='src;extensions/flet_uth_background_sync/src'; python -m pytest tests -q --tb=short }
if (-not (Wait-Job $job -Timeout 600)) { Stop-Job $job; throw 'pytest exceeded 600 seconds' }
Receive-Job $job
Remove-Job $job
ruff check src tests

$job = Start-Job { Set-Location '<worktree>'; $env:PYTHONPATH='src;extensions/flet_uth_background_sync/src'; python -m pytest -m windows_integration -q --tb=short }
if (-not (Wait-Job $job -Timeout 120)) { Stop-Job $job; throw 'windows_integration pytest exceeded 120 seconds' }
Receive-Job $job
Remove-Job $job

git diff --check
rg -n "password|bot_token|webhook|user_sid" src/platform_utils/single_instance.py src/gui/view_models/settings_form.py tests/test_windows_single_instance.py
rg -n "while True|\.wait\(\)" src/platform_utils/single_instance.py scripts/test_windows_single_instance_e2e.ps1
rg -n "Wait-Process" scripts/test_windows_single_instance_e2e.ps1
```

- First bounded full suite: **830 passed, 24 skipped in 10.80 seconds**.
- Separate real-Windows marker: **2 passed, 852 deselected in 1.51 seconds**.
- `ruff check src tests` and `git diff --check`: passed.
- The sensitive-name scan returned only expected protocol/field identifiers,
  `repr=False` declarations, and synthetic SID literals in tests; it found no
  secret value logging in the scoped files. The wait scan found one intentional
  receiver `while True`, whose `wait_many` is bounded to 250 ms and exits on
  shutdown; it found no bare `.wait()` and no `Wait-Process`.
- A development GUI launch was deliberately not run. No verified packaged or
  installed candidate existed in this worktree, so installed-build manual
  activation and the packaged five-scenario E2E were also not run and are not
  claimed as passing. The real Win32 integration above verifies the kernel
  ownership, acknowledgement, manual SHOW, silent autostart, teardown, namespace
  reuse, and DACL boundary without launching Flet.

## Final Windows activation lifetime hardening (2026-08-04)

- Windows desktop ownership and secondary handoff now complete before the first
  `flet` import inside `src/main.py`. Non-Windows and web paths retain their
  bypass, while an acknowledged or failed secondary can exit without loading a
  second Flutter/Python UI runtime.
- The activation receiver clears its manual-reset readiness event on every
  receiver exit, including `wait_many` adapter faults. A dead receiver therefore
  cannot leave a stale acknowledgement that makes a later manual launch report
  a false successful SHOW handoff; close remains bounded and idempotent after
  this fault path.
- `TrayApp.close()` invokes `icon.stop()` exactly once on an owned daemon helper,
  so a blocking native stop cannot block the caller. One monotonic deadline is
  shared across joining that helper and the owned tray daemon; neither the
  current thread nor a non-daemon thread is joined. Setup waits are clamped to
  **3.0 seconds** and the complete close budget to **1.0 second**; negative waits
  become zero and non-finite waits cannot block indefinitely. Repeated close
  calls retry only bounded joins and never invoke stop again. A native stop
  exception is recorded under the lifecycle lock; after joining the helper,
  every current or later close reports `False` instead of falsely certifying a
  clean shutdown.
- Setup rechecks closure after dependency loading and atomically publishes and
  starts a candidate icon/thread under the lifecycle lock. Therefore either
  setup wins and close observes both owned resources, or close wins and no tray
  icon/thread can be published or started afterward. `AppController` closes the
  broker then tray before releasing page-owned events, coordinator, and Moodle
  client resources.
- Focused activation/tray regression suite: **57 passed in 1.40 seconds**.
  Bounded full suite after these review fixes: **839 passed, 24 skipped in
  9.95 seconds**. `ruff check src tests` and `git diff --check` passed; no GUI
  or bundle process was launched.

## Private diagnostic report schema (2026-08-04)

- Added a dedicated `diagnostics` boundary with immutable Pydantic models for
  consent, lifecycle phase, normalized frames, local construction context, and
  the versioned report payload. Every model rejects unknown fields; report
  strings and frame count/line ranges are bounded.
- The remotely eligible report deliberately has no exception message, raw
  traceback, username, Moodle data, or stable device identifier. Local
  `source_root` context is excluded from serialization.
- Focused schema verification: **2 passed**. `ruff check` for the new package and
  test plus `git diff --check` passed. The planned pytest-timeout option was not
  available in this environment, so the focused run used the shell's finite
  20-second process timeout instead.

## Pre-persistence diagnostic redaction (2026-08-04)

- Diagnostic exception reports are now assembled exclusively from normalized
  exception type and traceback metadata. Exception messages, arguments, causes,
  contexts, absolute external paths, and local source roots never enter the
  serialized report.
- Application frames are source-relative when they belong to the configured
  source tree and basename-only otherwise. Identifiers, paths, frame count, and
  fingerprint inputs are allow-list normalized and bounded; event UUID and
  occurrence time do not affect deterministic grouping.
- Local operational log text has a separate defensive sanitizer for credentials,
  authorization values, URLs, email addresses, home-directory paths, control
  characters, unprintable values, and oversized input. It is not used as a
  substitute for the report's typed allow-list boundary.
- Focused privacy verification: **26 passed**. Scoped Ruff and `git diff --check`
  passed; the pytest process used a finite 20-second shell timeout.
- Reviewer hardening now redacts over a fixed 1 KiB lookahead before enforcing
  the 4 KiB log-output cap. If sanitized text still crosses the cap, the
  unfinished trailing token is replaced fail-closed instead of being emitted as
  a recognizable email, credential, URL, bearer token, or user-path fragment.
- Cross-cutoff coverage exercises both split family prefixes and variable-length
  values for email, bearer, URL, key/value, Windows user path, and Unix user path,
  including a one-million-character synthetic input while regex work remains
  bounded to the fixed scan buffer.

## Bounded, redacted application logging (2026-08-04)

- Replaced the two import-time `FileHandler` blocks in `src/main.py` with one
  diagnostics-owned `RotatingFileHandler`, configured only after the platform
  data directory exists and without changing the pre-Flet Windows ownership
  bootstrap.
- The local application log is capped at 2 MiB with three backups. The exact
  legacy root `data_dir/debug_app.log`, `logs/app.log`, and the three owned
  backups are checked before the new handler opens. Oversized regular files and
  unsafe symlinks at only those paths are unlinked without following or
  modifying their targets; unrelated names remain untouched.
- The owned formatter sanitizes the complete final record, including formatted
  arguments, exception output, and stack information, immediately before the
  file write. Formatting failures fall back to bounded non-sensitive text.
- Configuration is process-idempotent. `LoggingRuntime.close()` is idempotent
  and removes/closes only its owned handler, leaving every pre-existing root
  handler untouched.
- Focused logging verification passed with **8 tests**. Logging/config/main
  startup regression verification passed with **54 tests**; `ruff check src
  tests` and `git diff --check` passed.

## Atomic bounded diagnostic spool (2026-08-04)

- Added a diagnostics-owned offline queue that accepts only validated
  `DiagnosticReport` instances and revalidates their serialized schema before
  persistence. Entries are written with exclusive-create, flush, file fsync,
  and atomic replace; temporary files are cleaned on every failure path.
- Queue pruning is deterministic by report time, event ID, and filename. It
  removes invalid/expired direct regular entries, deduplicates fingerprints,
  and retains at most **20 events**, **1 MiB**, and **7 days** of reports.
- A process-wide per-root reentrant lock serializes multiple spool instances.
  Directory scans never recurse or follow symlinks; initialization rejects a
  symlink root and every operation fails closed if the root is replaced.
  Acknowledge and clear remove only validated or explicitly owned direct regular
  JSON/hidden-temp children, leaving nested/unrelated entries and link targets
  untouched.
- Focused spool verification passed with **12 tests**, including simulated
  replace failure, concurrent dedupe/pruning, corruption recovery, exact caps,
  and live Windows symlink cases. Scoped Ruff and `git diff --check` passed.
- Review hardening added a bounded five-second Windows named mutex so queue
  mutation is serialized across application processes, not only threads. An
  abandoned owner is recoverable and stale temp cleanup occurs only after the
  next owner acquires the mutex; an active fsynced temp can no longer be removed
  before its atomic replace.
- Windows roots and entries are opened without traversing reparse points. Root
  volume/file ID is captured before/after canonicalization and checked on every
  operation; symlinks and junctions are rejected. Queue entries use stable
  volume/file IDs, and deletion is applied to the verified open handle, so a
  same-sized replacement cannot be deleted through a path race. The expanded
  spool suite passes **15 tests**, including real spawned-process, junction, and
  same-size replacement regressions.
- A follow-up root-namespace review found that validating and then closing the
  directory handle left a junction-swap window before scanning. Each Windows
  transaction now holds the verified root handle without delete sharing and an
  fsynced, exact-identity operation guard until all queue work finishes. This
  prevents the root from becoming empty/removable during the transaction, while
  exact-handle cleanup prevents the guard from targeting a replacement. A
  synchronized spawned-process regression proves the swap is blocked and an
  outside `foreign.json` remains untouched. The diagnostics set now passes
  **64 tests** and explicitly proves a competing spool process remains blocked
  until the active writer releases its fsynced temp transaction.

## Consent-gated anonymous diagnostic delivery (2026-08-04)

- Crash-reporting consent remains tri-state and defaults/migrates to
  `not_asked`. Both `not_asked` and `disabled` construct no Sentry client and
  perform no diagnostics network work; `disabled` also clears the exact owned
  spool immediately. An enabled but unconfigured installation keeps its local
  queue and performs no network work.
- Public runtime configuration accepts only an HTTPS Sentry ingestion DSN with
  a public key and numeric project ID. Query, fragment, password, management or
  auth-token forms fail closed. The generator writes only sorted
  `schema_version` and `sentry_dsn` fields through same-directory atomic
  replacement; an empty build value produces a truthful unconfigured asset.
- Because `[tool.flet.app].path = "src"`, the generated asset contract is
  `src/assets/diagnostics-config.json` (not a repository-root `assets` folder).
  Packaged loading resolves `FLET_ASSETS_DIR` and never consults
  `UTH_SENTRY_DSN`; that override is honored only when the caller explicitly
  enables development mode.
- Sentry is initialized lazily with default integrations and PII disabled, no
  breadcrumbs or traces, and a `before_send` callback that discards the SDK
  candidate and reconstructs the complete event from the validated report
  allow-list. The outcome-aware synchronous transport uses the remaining
  bounded deadline and treats only an actual HTTP 2xx response as confirmed.
  Event IDs returned by SDK queueing are never considered delivery proof.
- Confirmed reports alone are acknowledged. Offline, timeout, HTTP 429/5xx,
  SDK filtering, and other HTTP rejection outcomes retain the report. Retry
  delay is bounded and suppresses an immediate second network attempt; a flush
  budget is clamped to **0.1–5.0 seconds**.
- The config/spool/transport regression set passes **117 tests in 10.05
  seconds**. The real Sentry SDK 2.x envelope path was exercised with a local
  intercepted HTTP boundary (no external report was sent). Scoped Ruff and
  `git diff --check` pass.
- Delivery hardening now installs an explicit no-redirect urllib handler.
  Diagnostic POST redirects are retained as `http_rejected`; neither the
  envelope body nor public Sentry auth header can be replayed to a second
  origin. A bounded two-origin loopback regression verifies exactly one request
  reaches the configured origin and none reaches the redirect target. Socket
  delivery remains synchronous, and a slow-origin regression confirms the
  configured deadline returns without an application-owned background sender.
- NaN and positive/negative infinity are rejected before Sentry construction or
  network work. Non-finite `Retry-After` values are ignored in favor of the
  worker's bounded exponential delay.
- Every Flet invocation in Android/iOS/Windows release workflows and the local
  Android and Windows EXE installer paths now atomically generates
  `src/assets/diagnostics-config.json` immediately after the previous build and
  before the next one. GitHub uses the public `vars.SENTRY_DSN` value; absent
  values generate the explicit empty/unconfigured asset. A release-hardening
  test discovers both literal and command-object build invocations across every
  workflow YAML and PowerShell build script. It now locks all **nine** actual
  Flet builds, including both passes in `scripts/build_android.ps1`.
- Review-focused transport/config/release tests pass **61 tests in 3.01
  seconds**; broader config/spool/release regression tests pass **142 tests in
  13.53 seconds**. Full source/test Ruff and `git diff --check` pass.

## Chain-safe diagnostic runtime lifecycle (2026-08-04)

- Added `DiagnosticRuntime` as the sole owner of Python main-thread, worker
  thread, unraisable, asyncio-loop, and Flet-page failure hooks. It records only
  actual `BaseException` objects through the existing allow-listed report
  builder, uses a thread-local recursion guard, chains prior handlers, and
  restores a hook only while it still owns that hook.
- The run marker contains exactly schema version, app version, coarse UTC
  minute, phase, and `clean=false`. It is written by fsynced same-directory
  replacement; corrupt or unsafe markers never claim a crash. A prior valid
  uncleared marker means only `unclean_previous_exit`, and clean close removes
  only the marker identity written by this runtime.
- The diagnostics directory rejects links/reparse points and stays pinned for
  the runtime with a Win32 handle plus an fsynced operation guard. The guard
  keeps a same-user junction swap from replacing the root during marker/fault
  work and is recovered only when it is a direct regular stale file. Marker,
  guard, and native-fault link targets are never followed or modified.
- Faulthandler starts only when no prior global owner exists. Its fresh file is
  opened without following a reparse point, remains owned by its exact open
  handle, and is truncated on that handle to **256 KiB** before close. A
  chain-wrapper around later successful `faulthandler.enable()` calls prevents
  shutdown from disabling a later owner; the wrapper is restored only while
  still runtime-owned.
- Diagnostic delivery is submitted once to a single background executor;
  startup never waits for network delivery and shutdown calls
  `shutdown(wait=False, cancel_futures=True)`. A reference is displayed only
  when the spool confirms a durable event; deduplication reuses the durable
  queued event ID, while failed/oversized capture displays no false reference.
- `src/main.py` preserves Win32 single-instance bootstrap before importing
  Flet, starts diagnostics before GUI imports, attaches the page immediately,
  replaces traceback UI/log output with a reference-only screen, and leaves the
  marker on unhandled `BaseException`/native abort. Ordinary or explicitly
  handled runner exits close cleanly. Broker-close failure cannot skip runtime
  cleanup.
- Focused runtime/main/logging/config verification passes **86 tests in 2.55
  seconds**. The complete test suite exited successfully under a per-test
  **180-second** timeout; `ruff check src tests` and `git diff --check` pass.
- Faulthandler ownership review found a close race between a later successful
  `enable()` call and its supersession flag. The tracked enable call and flag
  assignment now execute under the same runtime lifecycle lock used by close,
  so close can neither disable nor close resources across a partially published
  later owner. A failed later enable does not claim ownership, and a wrapper
  captured before close remains safe when invoked afterward. Deterministic
  barrier coverage bounds every wait/join and reproduces the former race.

## Bounded diagnostic crash-boundary evidence (2026-08-04)

- Added real child-process coverage for uncaught main-thread, worker-thread,
  async-main, and unraisable exceptions. Each child constructs the production
  `DiagnosticRuntime` boundary with explicit disabled consent, an injected
  no-network delivery, deterministic safe context, and one exception whose
  private message contains email, Moodle sesskey, and token-shaped values.
- Every Python boundary writes exactly one schema-valid report, and none of the
  private values enter its serialized bytes. Main/async children preserve their
  non-zero process exit, while worker-thread/unraisable children preserve normal
  process exit. Raw captured stderr is never rendered by test assertions; only
  bounded byte counts and return codes cross the parent test boundary.
- The native-abort child fsyncs the marker and local faulthandler evidence before
  `os.abort()`. It leaves an unclean marker and no fabricated Python report. A
  separate clean child proves ordinary close removes the marker and creates no
  report. Every `subprocess.run` has a ten-second deadline, creates no descendant
  process, and relies on its documented kill-and-wait behavior on timeout.
- Focused subprocess verification passes **6 tests in 1.80 seconds**; combined
  runtime/subprocess verification passes **36 tests in 2.48 seconds**. Two
  initial bounded full-suite runs each reached **991 passed, 24 skipped** and
  exposed the same Windows socket-scheduling threshold issue. After that timing
  guard was fixed independently, the bounded full suite passed with **992
  passed, 24 skipped in 50.81 seconds**; its runner exited normally with no
  child or test session left behind.

## Anonymous Windows crash correlation (2026-08-04)

- Run-state schema 2 now records a local-only, minute-coarse UTC start time,
  periodically refreshed last heartbeat, lifecycle phase, app version, and a
  strict executable basename. A daemon heartbeat refreshes the atomic marker
  every minute; clean shutdown signals it and joins for at most 0.5 seconds.
- Only Windows installations with a valid prior unclean marker whose heartbeat
  is no more than ten minutes old query the Application event channel. The
  production adapter requests provider `Application Error`, Event ID 1000,
  reverse chronological order, one batch of at most 50 records, and a one-second
  `EvtNext` timeout. It never formats event messages and discards paths, report
  IDs, user/machine/process data, command lines, and unrelated event fields.
- Correlation requires the application basename to match case-insensitively and
  the event time to fall inside the prior run window. Remotely eligible evidence
  is limited to a normalized exception code, a 128-character-safe faulting
  module basename, and a minute-coarse event time. Permission, API, timezone,
  malformed, future, stale, oversized, and unrelated inputs fail closed.
- Native code/module metadata is a strict pair and is attached to exactly the
  next durable sanitized report for the unclean run. Capture serialization
  prevents concurrent reports from consuming it twice; a failed enqueue keeps
  it available for the next durable report. Missing Windows evidence preserves
  the truthful `unclean_previous_exit` classification and makes no native-crash
  claim.
- Focused Windows evidence, redaction, transport, and runtime verification
  passes **132 tests in 6.65 seconds**. The bounded full suite passes **1022
  tests with 24 skipped in 49.49 seconds**. `ruff check src tests` and `git
  diff --check` pass, and bounded tests assert heartbeat/capture helper threads
  terminate before returning. A broader `ruff check src tests scripts` still
  reports 18 pre-existing issues confined to `scripts/debug_panel_test.py` and
  `scripts/notification_system_test.py`; no Task 8 file is implicated.
- Review hardening separates clean and unclean classifications in the content
  fingerprint. An identical exception already queued during a clean run can no
  longer absorb the next run's `unclean_previous_exit=true` report, while
  reports within the same classification still deduplicate. The production
  event-log adapter now closes real pywin32 `PyHANDLE` objects through their
  `.Close()` method exactly once, including query, read, and render failure
  paths; it does not call a nonexistent module-level `EvtClose` function.
- Review-fix RED reproduced six failures. The final focused regression set
  passes **130 tests in 6.48 seconds**, and the bounded full suite passes **1026
  tests with 24 skipped in 48.01 seconds**. `ruff check src tests` and `git diff
  --check` pass, and the full runner exited normally with no helper process or
  heartbeat thread left behind.

## Verified Flutter runner diagnostic bridge (2026-08-08)

- Windows release builds now accept only the immutable official Flet 0.86.5
  build template whose SHA-256 is
  `8f95dc20ef6d901d9b5ee59f00e33d19f1d2bc6be8d6d3b800c4aab3d7315b73`.
  The patcher rejects unknown hashes, changed anchors, duplicate/traversal/link
  ZIP members, and non-atomic output. It writes a stored, normalized ZIP whose
  reviewed deterministic SHA-256 is
  `f44e29a58394f7e5a47a72bee1a54033106cef2a43b94e7b06e58bb464630a00`.
- The generated Dart runner installs Windows-only `FlutterError.onError` and
  `PlatformDispatcher.instance.onError` wrappers. Each wrapper synchronously
  flushes a bounded record before invoking the prior handler. Records contain
  only normalized runtime type, at most sixteen normalized symbols, boot/GUI
  phase, and a UTC minute; no exception message, raw stack, path, account, URL,
  or Moodle value crosses the bridge. The JSONL bridge never exceeds 64 KiB and
  direct links/non-files are rejected before writing.
- Python startup reads only the exact direct regular bridge file through the
  existing no-follow identity boundary. Unknown fields, unsafe identifiers,
  malformed JSON, non-minute timestamps, oversized files/records, stale/future
  evidence, and unsafe replacements fail closed. Invalid owned files are
  deleted with an exact-file operation and only a constant redacted reason is
  logged. Valid evidence uses the existing sanitized report builder; the bridge
  is deleted only after every report is durable, so a partial spool failure is
  retried safely and deduplicated on the next start.
- Windows CI and the local installer builder download with a finite timeout,
  verify the official hash, prepare the pinned template before Flet, pass it via
  `--template`, and verify generated `build/flutter/lib/main.dart` immediately
  afterward. Android and iOS builds never receive this Windows-only patch. All
  Windows release workflow steps now have explicit finite timeouts.
- The final focused fixture/runtime/release set passes **75 tests**. A bounded
  full suite passes **1053 tests with 24 skipped in 20.10 seconds**; `ruff check
  src tests` plus both new scripts, PowerShell/YAML parsing, and `git diff
  --check` pass. A real bounded Flet 0.86.5 Windows build completed in **354.6
  seconds**, generated `uthelper.exe`, and the generated-source verifier passed.
  Flutter analysis of the final synchronous patch had no errors (only the two
  existing official-template unused-import notices). Independent re-review
  reported no remaining Critical or Important findings.

## Published diagnostic privacy and live-consent boundary (2026-08-08)

- `docs/PRIVACY.md` is the public contract for anonymous crash diagnostics. It
  states the explicit opt-in boundary, the remote allow-list and forbidden
  Moodle/account data, the lack of a stable device identifier, the local
  20-report/1-MiB/7-day limits, disable/delete behavior, the unclean-exit
  caveat, and the network-visible IP/Sentry-retention limitations. The README
  links to this contract rather than implying diagnostics are unconditional.
- Successful durable Settings saves now publish an in-process notification
  through a small config-owned subscription boundary. The diagnostic runtime
  subscribes once and unsubscribes on close: disabling clears its owned spool
  synchronously without a network request, while enabling schedules only the
  existing bounded delivery attempt. Failed saves do not change live consent.
  Subscriber failures are isolated and logged without values.
- CI has a least-privilege, ten-minute `Private diagnostics` job that installs
  no release DSN and executes the complete diagnostic boundary set with a
  per-test timeout. A contract test guards the job name, permissions, timeout,
  file list, and absence of Sentry configuration.
- Independent review found that a consented flush could outlive revocation and
  that post-revoke exceptions could recreate the queue. A shared live-consent
  gate now serializes revocation with report capture, lazy transport creation,
  and every bounded send. Revocation waits only for an already-started bounded
  request, then atomically blocks later sends/captures and clears the queue and
  Flutter bridge. Before opt-in, no report is captured or delivery task queued.
  A blocking two-report concurrency test proves that the second request never
  starts after revoke returns.
- The exact diagnostic release gate passes **212 tests in 11.89 seconds**. The
  focused config/runtime/privacy set passes **130 tests in 3.94 seconds**, and
  the bounded full suite passes **1062 tests with 24 skipped in 22.15 seconds**.
  `ruff check src tests scripts`, YAML parsing, `git diff --check`, and the
  reviewed forbidden-term scan pass. The only scan matches are the public
  forbidden-field documentation, rejection/redaction code, and GitHub Actions
  references to encrypted signing secrets; no diagnostic payload or CI DSN is
  present. Two legacy manual test scripts received only mechanical Ruff fixes.

## Trusted update manifest domain (2026-08-08)

- Update discovery now has immutable `RuntimeTarget`, `ReleasePackage`,
  `ReleaseManifest`, and `UpdateCandidate` domain types. Schema 2 parsing is
  allow-list based: unknown/missing fields, nonnumeric versions, unsupported
  target triples, unsafe URLs, mismatched extensions/strategies, invalid sizes,
  digests, and signer fingerprints fail closed.
- Selection matches platform, architecture, and installed channel exactly;
  duplicate matches are rejected and current/older releases produce no
  candidate. Schema 1 is retained for one discovery-only compatibility window
  and can never authorize automatic installation.
- The new manifest suite plus legacy updater compatibility suite passes **20
  tests**; focused Ruff and whitespace gates pass.

## Bounded verified update transport (2026-08-08)

- GitHub discovery now requires exactly one manifest asset from a stable
  release, uses a 20-second timeout and 1-MiB JSON bound on every request, and
  rejects invalid tags, duplicate manifests, unapproved hosts, and malformed or
  mismatched manifests without guessing a release asset. Schema 1 candidates
  remain visible for release notes but expose no downloadable installer.
- `VerifiedDownloader` writes to a unique `.part` path, enforces a 180-second
  total deadline, checks cooperative cancellation before connect and every
  chunk, caps bytes at the manifest size, fsyncs, verifies exact size and
  SHA-256, and only then atomically replaces the destination. Every failure
  removes the partial file; the legacy callback API delegates to this boundary.
- Manifest and transport compatibility verification passes **23 tests**;
  focused Ruff passes.

## Windows update trust and channel boundary (2026-08-08)

- Runtime targeting checks Windows package identity first, otherwise reads only
  the machine-scoped MSI channel marker and defaults an absent marker to the
  bootstrapper channel. It never infers the installed channel from the current
  filename. Android/iOS targets remain isolated behind the cross-platform
  adapter.
- Windows verification binds exact size/SHA-256 and MSI/EXE container magic to
  a valid, timestamped Authenticode signature. Both manifest signer identity
  and fingerprint must match native evidence, and the fingerprint must also be
  present in the signed application's source-owned trust set. MSI product,
  version, UpgradeCode, and x64 template or Burn product/version are probed by
  bounded, argument-safe PowerShell processes.
- Installer launch accepts only the manifest-approved MSI or Burn strategy,
  waits at most two seconds for immediate failure, and owns bounded exact-
  process cancellation. Tasks 1-3 plus architecture boundaries pass **35
  tests**; focused Ruff passes. The production trust set intentionally remains
  empty until the release certificate fingerprint is reviewed and pre-shipped.

## Android installed-signer update boundary (2026-08-08)

- The Python/Flet/Kotlin bridge now carries required APK byte size, package ID,
  monotonic versionCode, and manifest certificate SHA-256, plus an explicit
  `cancel_update` path. Kotlin owns one atomic request and checks cancellation
  before connection, around every bounded read, and before installer launch;
  partial files are removed in `finally`.
- APK bytes must come through approved HTTPS GitHub hosts, finish within the
  180-second/20-second socket bounds, and match exact size and SHA-256 before
  Android package metadata is read. The archive must have the running package
  ID, the exact expected and newer versionCode, contain the manifest signer,
  and share a signer/signing-lineage certificate with the currently installed
  app. Thus a tampered manifest and attacker APK cannot redefine local trust.
- Python bridge contracts pass **18 tests**. Both debug and release Android JVM
  tests pass under Gradle 8.14 with `--no-daemon` in **50 seconds**, including
  wrong-package, rollback, attacker-signer, and signing-lineage cases. The
  standalone test invocation receives the official cached Flutter embedding JAR
  through an optional Gradle property; packaged builds keep their host-provided
  Flutter dependency.

## Default-on trusted update coordinator (2026-08-08)

- Settings schema 3 migrates an absent `AUTO_UPDATE_ENABLED` key to `True` and
  exposes both the default-on switch and a manual `Kiểm tra ngay` action. The
  controller delegates both paths to one coordinator rather than retaining a
  second legacy download/install implementation.
- One daemon worker owns discovery, download, verification, readiness, and
  confirmation state. Its command queue is fixed at eight entries with
  coalesced manual/automatic/preference commands; every wait, network boundary,
  cancellation, and shutdown join is bounded. Automatic checks queued before a
  preference disable and all queued checks after shutdown are rejected before
  network I/O, while manual checks remain available when automation is off.
- A verified installer is never launched before explicit confirmation. Schema
  1 opens only GitHub release notes, iOS opens only an allow-listed Apple store
  URL, Windows exits only after the installer acknowledges handoff, and Android
  forwards exact package ID, derived monotonic versionCode, byte size, SHA-256,
  and certificate fingerprint to the native installed-signer verifier.
- Downloaded packages are deleted for every verifier rejection or exception.
  Preference disable cancels an in-flight download but cannot cancel a user-
  confirmed installer; shutdown retains exact-process cancellation only until
  a successful handoff. Independent review found and verified fixes for queued
  check races, pre-start download stalls, unbounded command growth, rejected
  cache cleanup, and post-shutdown network dispatch.
- The final repository suite passes **1110 tests with 24 skipped in 22.15
  seconds**. Full Ruff, bytecode compilation, and whitespace gates pass, and
  the final independent Task 5 re-review reports PASS.

## Exact signed release inventory (2026-08-08)

- `pyproject.toml` is the sole authored application version and is now 2.2.0.
  Release tags must exactly equal `vX.Y.Z`; Android/iOS build numbers derive as
  `major*1_000_000 + minor*1_000 + patch`, with every component restricted to
  0..999. The transitional Inno wrapper receives this value mechanically and
  cannot author a competing version.
- A release is valid only when its external file set is exactly IPA, APK, Burn
  EXE, and MSI with canonical versioned names. Container magic, byte hash,
  native product identity, architecture, signer identity/fingerprint,
  signature, Windows timestamp, platform-specific check names, commit SHA, and
  workflow run ID are bound by one exact evidence record per package. Unknown
  assets, evidence fields, MSIX/AppInstaller leftovers, renamed ZIPs, and
  missing formats fail closed.
- Schema 2 manifests can only be generated from that verified inventory. Each
  GitHub asset URL must exactly equal its canonical quoted release URL; manifest
  bytes, architecture, signer, and fingerprint must equal native evidence. iOS
  alone carries an external install strategy and accepts only exact HTTPS
  `apps.apple.com` or `testflight.apple.com` hosts.
- `SHA256SUMS` is deterministic LF-only output over the four packages plus the
  manifest. Its parser rejects malformed, duplicate, missing, extra,
  self-referential, traversal, reordered, or mismatched entries. Both canonical
  CLIs bootstrap correctly under isolated Python execution.
- Task 6 focused verification passes **48 tests**, and the full suite passes
  **1143 tests with 24 skipped in 36.63 seconds**. Ruff, release YAML parsing,
  whitespace checks, and the final independent review all pass.

## WiX MSI and Burn release path (2026-08-08)

- WiX 7 is now the sole Windows installer authoring path: a machine-scoped x64
  MSI with one stable UpgradeCode and an x64 Burn bootstrapper with a separate
  stable UpgradeCode. The legacy Inno source was removed and its wrapper now
  delegates to the canonical, version-derived WiX build under a 30-minute
  exact-process deadline.
- The build fails before restore unless the owner explicitly supplies
  `WIX_EULA_ACCEPTED=wix7`. MSI/Burn builds, WiX validation/extraction, Burn
  detach/reattach, and every SignTool call are bounded. Signing follows the
  required MSI, detached engine, reattached bundle, outer bundle sequence with
  SHA-256 and RFC3161 timestamping.
- Native verification requires exact Authenticode subject/fingerprint and
  timestamp, MSI ProductName/ProductVersion/UpgradeCode/x64 tables, and Burn
  Registration version/scope/stable PrimaryUpgradeCode/x64 engine metadata.
  WiX extracts the embedded MSI under an extensionless payload ID, so the gate
  identifies exactly one MSI by its OLE header and then requires byte-for-byte
  SHA-256 equality with the canonical signed MSI.
- The bounded upgrade harness verifies distinct ProductCodes with one stable
  UpgradeCode, baseline install, injected deferred-action rollback, exact
  `InstallVersion` preservation, successful major upgrade, downgrade rejection,
  settings preservation, removal of both exact HKCU Run values, MSI and Burn
  uninstall, and clean final state. Cleanup accepts only success/already-absent,
  retries installer-busy three times with fixed sleeps, and does not mask the
  primary test failure.
- Real unsigned smoke authoring produced and ICE-validated
  `UTHelper-2.2.0.msi` and `UTHelper-Setup-2.2.0.exe` with zero warnings. A real
  Burn extraction confirmed `Win64=yes`, version 2.2.0, the stable bundle
  UpgradeCode, and extensionless embedded-MSI hash equality. Certificate gates
  and destructive install/upgrade E2E remain release-runner checks because this
  workspace has neither the protected signing certificate nor a signed baseline.
  Task 7 focused tests pass **25/25**; the full suite passes **1157 tests with 24
  skipped in 40.29 seconds**, and focused Ruff plus PowerShell parsing pass.

## Monotonic signed Android release package (2026-08-08)

- Android now has the explicit lowercase package identity
  `com.uthelper.uthelper`. Release `versionCode` is not an independent input: the
  native verifier derives `major*1_000_000 + minor*1_000 + patch` again and
  rejects a caller-supplied mismatch before invoking Android SDK tooling.
- The protected release workflow decodes one backed-up keystore only beneath
  `RUNNER_TEMP`, passes passwords solely through Flet signing environment
  variables, uses the public alias/fingerprint as GitHub variables, and runs the
  notification-patcher two-pass build with exact versionName/versionCode.
  `--yes` replaces an unbounded stdin pipe.
- Verification invokes the newest numeric Android build-tools `apksigner` and
  SDK `apkanalyzer` with 60-second deadlines. It requires canonical ZIP magic,
  exactly one pinned signer, package/version/build identity, and parses manifest
  XML so all five notification components must be exact `<receiver
  android:name=...>` entries. Evidence SHA-256 is streamed and atomically
  written with the expanded Android native-check set consumed by the exact
  release inventory.
- Unprivileged Android CI cannot emit a release-looking file. It renames output
  to a commit-bound `unsigned-diagnostic` APK, appends a unique diagnostic marker
  to invalidate Flet's debug signature, and requires `apksigner verify` to fail
  before upload. It never receives release signing inputs or attestation.
- Task 8 focused verification passes **60 tests**; the full suite passes **1166
  tests with 24 skipped in 30.72 seconds**. Focused Ruff, YAML parsing,
  whitespace checks, and independent re-review pass.

## Genuine Apple Distribution IPA path (2026-08-08)

- Unprivileged iOS CI now builds only `ios-simulator` and publishes a
  commit-bound diagnostic ZIP; it never uses the `.ipa` extension. The protected
  release job alone imports a P12 into a unique ephemeral keychain, installs one
  exact provisioning profile UUID, and runs Flet's `app-store-connect` export
  with canonical version/build number, team, profile, and signing identity.
- IPA verification requires one Payload app, strict deep code-sign validation,
  arm64 Mach-O, exact bundle/version/build identity, App Store distribution
  profile with no provisioned devices, future expiration, `get-task-allow=false`,
  and exact application/team entitlements in both profile and signed app. The
  extracted leaf certificate SHA-256 must be pinned and present in the profile's
  `DeveloperCertificates`; evidence is atomically emitted with the expanded
  native check set consumed by release inventory.
- Upload uses the Xcode-bundled Transporter with a 1,200-second hard deadline,
  one exact `private_keys/AuthKey_<id>.p8` at POSIX mode 0600, and fail-closed
  return/output checks. The base64 key is unset after decode and the Python
  launcher strips all known signing secrets from the Transporter child
  environment. It never prints Transporter output or private material.
- An `always()` cleanup restores the original user keychain list and removes
  only the exact imported profile, ephemeral keychain, P12/profile files, and
  Transporter key directory. Task 9 focused verification passes **52 tests with
  1 platform-mode test skipped on Windows**; Bash syntax, Ruff, YAML, whitespace,
  and independent re-review pass. The full repository suite passes **1173 tests
  with 25 skipped in 34.18 seconds**.

## Atomic exact release transaction (2026-08-08)

- The tag workflow now has five stable job IDs: source validation, three native
  signed builds, and one final exact publication job. Every third-party action
  is full-SHA pinned, permissions are job-local, signing jobs use only the
  protected `release` environment, and every job/step has a finite timeout.
- A tag must equal the canonical project version and be contained in `main`.
  Validation runs the complete Python and extension suite before any signing
  job can begin. Android deliberately retains its two-pass patched Flet build,
  so public diagnostics config is regenerated immediately before both passes.
- Each native job verifies package identity/signature and emits SHA-bound
  evidence before attesting and uploading a named current-run artifact. The
  final job reconstructs exactly one IPA, APK, MSI, and Burn EXE, creates the
  schema-2 manifest and deterministic five-entry `SHA256SUMS`, then attests and
  verifies all six public files against the exact release workflow and source.
- Publication starts only after all local gates pass. It requires an exact 404
  preflight, creates an empty draft, records its numeric ID, uploads six explicit
  names, validates the remote name/size/API-digest set, downloads every asset
  again, and compares bytes before publishing. Failure cleanup can delete only
  that same numeric record while it remains a draft with the same tag.
- Task 10 focused policy/metadata/inventory/manifest verification passes **81
  tests** after review caught and removed a Linux-incompatible Windows extra from
  source validation and restored the supported-version floor to `2.1.0`. Ruff,
  YAML loading, `git diff --check`, and actionlint 1.7.12 pass.

## Repository governance and final local gate (2026-08-08)

- All workflows now pin every third-party Action to a 40-character commit SHA,
  disable checkout credential persistence, and use read-only/default-deny token
  permissions outside the release publisher. CI dependency auditing is
  fail-closed rather than an informational `|| true` command.
- CODEOWNERS covers the repository and names release/update-sensitive paths;
  structured contributor, pull-request, private security-reporting, and weekly
  Dependabot policies are committed so serious fork-based contributions have a
  clear review/test boundary without exposing secrets or student data.
- Production operator documentation names the exact protected environment
  secrets/variables and six assets. It explicitly distinguishes a local unsigned
  structure rehearsal from native signed release evidence and does not claim an
  absent Apple/Windows identity has passed.
- Final local Python regression passes **1184 tests with 25 skipped in 44.07
  seconds**; repository-wide Ruff, governance tests, release policy tests, YAML,
  whitespace, and actionlint 1.7.12 pass. Review expanded dependency auditing
  into compatible core, Android-build, and Windows matrices, added the safe PVR
  fallback/external enforcement checklist, and reserved the security label for
  real advisories. Android JVM execution is not claimed:
  the extension source contains no Gradle wrapper and this machine has no global
  Gradle installation, so the bounded command failed immediately before tests.
- The first clean post-merge run exposed a path-order bug that the linked
  worktree could not reproduce: an editable install already placed the main
  repository root behind site-packages, so isolated release CLIs imported an
  unrelated installed `scripts` package. Both CLI bootstraps now remove stale
  occurrences and place the current repository/source roots first
  deterministically. The original two failures then pass, and the complete
  post-merge suite passes **1184 tests with 25 skipped in 40.39 seconds**.

## Release-source keyring parity (2026-08-09)

- The first immutable `v2.2.0` release attempt stopped in the Linux source
  validation job before any native runner started. The release job installed
  the base project while the complete config tests require the same `keyring`
  test dependency that normal CI already installs; ten secure-storage tests
  therefore failed only in that clean release environment.
- Release-source validation now installs `keyring>=25.0.0` explicitly and a
  workflow contract test locks that dependency parity. The project version is
  `2.2.1` because the failed `v2.2.0` tag remains immutable and is not rewritten.

## Windows release console UTF-8 boundary (2026-08-09)

- The immutable `v2.2.1` release passed source and credential validation, then
  the Windows runner stopped before compilation when Flet printed its Unicode
  success marker through a CP1252 Python console. Android and iOS were cancelled
  after the Windows failure because exact publication could no longer proceed.
- The Windows release job now forces Python UTF-8 mode and UTF-8 standard-stream
  encoding for Flet and all Python subprocesses. A workflow contract test locks
  both variables. The next immutable release version is `2.2.2`.

## Unsigned iOS archive output path (2026-08-09)

- The immutable `v2.2.2` run built a valid no-codesign iPhoneOS archive, then
  failed before packaging because the workflow searched `build/ios/archive`.
  Flet copies the archive output into the project-level `build/ipa` directory;
  the run log confirmed `UTHelper.xcarchive` was produced before that mismatch.
- The release workflow now requires exactly one `.xcarchive` directly beneath
  `build/ipa`, and its contract test rejects the stale source-build path. The
  next immutable release version is `2.2.3`.

## Android merged-manifest verification boundary (2026-08-09)

- The immutable `v2.2.3` and `v2.2.4` runs both produced the signed 162.3 MB
  release APK. The apparent post-build Flet exit was diagnosed more precisely
  in `v2.2.4`: Flet returned successfully, then the first silent `grep` failed
  because the release workflow inspected the app source manifest. Plugin
  receivers are contributed by Android libraries and only exist in the final
  Gradle-merged APK manifest.
- Release verification now matches the already-passing Android PR workflow: it
  extracts the final APK manifest with `apkanalyzer` before checking every
  notification/background receiver. The independent Python release verifier
  repeats the merged-manifest check alongside the package version and pinned
  signing-certificate checks. The temporary non-zero-Flet workaround was
  removed because the evidence did not support that diagnosis. A workflow
  contract test rejects the source-manifest check. The next immutable release
  version is `2.2.5`.

## Android apksigner output compatibility (2026-08-09)

- The immutable `v2.2.5` run passed the merged-manifest checks and proved the
  APK had one valid V2 signature with the pinned certificate fingerprint. The
  independent evidence script nevertheless rejected it because newer Android
  Build Tools label the digest line `V2 Signer:` while its parser recognized
  only the older `Signer #1` label.
- The verifier now accepts both documented output families, including dotted
  scheme labels such as `V3.1 Signer:`, normalizes the digest, and requires at
  least one parsed identity with the complete distinct-identity set exactly
  equal to the pinned fingerprint. Regression tests cover old/current labels
  and reject mixed expected/unexpected fingerprints. The next immutable release
  version is `2.2.6`.

## Android receiver identity disambiguation (2026-08-09)

- The immutable `v2.2.6` run passed signing-certificate parsing, then the
  evidence verifier rejected receiver wiring even though the workflow's merged
  manifest checks passed. Offline inspection of the successful Android PR APK
  showed all five intended receivers plus WorkManager's separate
  `androidx.work.impl.background.systemalarm.RescheduleReceiver`. The verifier
  matched simple-name suffixes, so it incorrectly counted two receivers named
  `RescheduleReceiver`.
- Verification now requires each of the five exact fully-qualified receiver
  class names exactly once. Unrelated AndroidX receivers no longer collide,
  while missing, duplicated, or lookalike UTHelper/plugin identities still
  fail. The regression fixture includes the real WorkManager collision. The
  next immutable release version is `2.2.7`.

## Headless Windows trust import (2026-08-09)

- The immutable `v2.2.7` run completed Android and iOS successfully and passed
  the packaged Windows single-instance E2E, then timed out for five minutes in
  the certificate step. Its log stopped at `Import-Certificate` into the
  current-user Root store, consistent with a root-trust confirmation UI that a
  hosted runner cannot answer.
- The release job now imports the already SHA-256/subject-validated public leaf
  with non-interactive `certutil.exe -user -f -addstore`, checks the command exit
  code, resolves the exact SHA-1 thumbprint from the store, and repeats the
  SHA-256/subject validation before exporting cleanup state. The always-run
  cleanup uses headless `certutil -delstore` to remove only that exact
  thumbprint; a local import/identity/delete round trip passed and confirmed the
  PowerShell provider removal is subject to the same UI restriction. A workflow
  contract test rejects both interactive cmdlet paths. The next immutable
  release version is `2.2.8`.

## Hosted Windows machine-root trust scope (2026-08-09)

- The immutable `v2.2.8` run completed Android and iOS, but `certutil -user`
  still timed out for five minutes in the same current-user Root store. The
  local round trip proves the certificate and command are valid; the repeated
  hosted-only behavior isolates the blocker to current-user root policy/UI.
- GitHub's disposable Windows runner executes as Administrator, so release
  verification now installs the already-pinned public leaf temporarily into
  `LocalMachine\Root` with non-interactive `certutil`, resolves and revalidates
  the exact machine-store thumbprint, then always deletes that exact identity
  from the same store. Progress markers bracket PFX decode, identity validation,
  public export, and trust import so any future timeout is attributable without
  weakening verification. The next immutable release version is `2.2.9`.

## Hosted Windows SDK SignTool discovery (2026-08-09)

- The immutable `v2.2.9` run proved the machine-root change: certificate decode,
  pinned identity validation, trust import, and exact cleanup all completed.
  Android and iOS also completed, but Windows then failed because the hosted
  runner provides `signtool.exe` in the Windows SDK without adding it to PATH.
- Release signing now prefers a PATH-resolved SignTool and otherwise discovers
  the newest x64 candidate under `Program Files (x86)\Windows Kits\10\bin`, the
  same hosted-runner-compatible pattern already used by the MSIX packager. A
  release contract test rejects regression to an unqualified executable name.
  The next immutable release version is `2.2.10`.

## Draft release identity capture (2026-08-09)

- The immutable `v2.2.10` run completed Android, iOS, Windows signing, native
  verification, attestations, and exact inventory assembly. Publishing stopped
  safely before any assets were public because GitHub's release-by-tag endpoint
  returned 404 for the newly created draft, so its numeric ID was never stored.
- Publication preflight now enumerates all releases, including drafts, for the
  exact tag. Draft creation uses the REST endpoint directly and captures the ID
  from the creation response before upload. The cleanup trap therefore retains
  an exact immutable identity even while the release is still a draft. The lone
  empty `v2.2.10` draft was identity-checked and removed. The next immutable
  release version is `2.2.11`.

## Repository documentation and diagnostics hygiene (2026-08-11)

- Maintained documentation is now indexed in `docs/README.md` and separated into
  API, architecture, guides, testing, ADRs, and historical archives. Completed
  tool-specific plans were preserved under `docs/archive/` with explicit archive
  notices instead of appearing to be active work.
- The refactoring log moved out of the repository root, and all live references
  in agent rules, README, and governance tests were updated. Two unreferenced
  v2.1.0 screenshots were removed from Git history's current tree.
- `scripts/debug_panel_test.py` and `scripts/notification_system_test.py` were
  removed after bounded execution proved they were stale, outside pytest
  collection, and failing against current async/module boundaries. Repeatable
  script entry points are now catalogued in `scripts/README.md`.
- Verification: 47 focused governance/redaction tests passed; `ruff check .`,
  `python -m compileall -q src tests scripts`, Markdown relative-link validation,
  and `git diff --check` passed. A wider local run reached 1269 passed and 25
  skipped; its seven failures were isolated to optional dependencies absent from
  the shell environment (`flet_uth_background_sync` and the diagnostics SDK).

## Gitflow governance correction (2026-08-11)

- Research against Vincent Driessen's original versioned-release model and
  GitHub's current ruleset/merge documentation confirmed that long-lived
  `main`/`develop` integration requires merge ancestry. The previous linear,
  squash/rebase policy duplicated equivalent release commits and made a later
  `develop -> main` promotion conflict.
- The repository policy now treats `main` as production, `develop` as integration,
  sends routine work to `develop`, promotes releases from `develop` to `main`, and
  sends hotfixes from `main` back to `develop`. Protected PRs use merge commits.
- Policy-as-code renders and audits repository merge settings plus the protected
  branch ruleset. CI validates PR direction. Review, CODEOWNER approval, resolved
  threads, strict checks, deletion protection, and non-fast-forward protection
  remain fail-closed; only the incompatible linear-history rule is removed.

## v2.2.12 patch release preparation (2026-08-11)

- The released `v2.2.11` tree was compared with `main` under Semantic
  Versioning 2.0.0. The user-visible delta contains backward-compatible fixes
  for packaged version discovery, post-install application launch, and Moodle
  submission upload/delete behavior, plus clearer Vietnamese labels. It adds no
  incompatible public API and no new public feature, so the canonical version
  advances by one patch to `2.2.12` rather than a minor or major release.
- `pyproject.toml` remains the sole authored version source. Release metadata
  resolves `v2.2.12` to build number `2002012`; runtime version files and native
  package versions continue to be generated mechanically from that source.
- Release-focused verification passes **89 tests**. The complete source and
  background-extension suite passes **1291 tests with 25 skipped in 27.35
  seconds**; repository-wide Ruff, bytecode compilation, and `git diff --check`
  pass.

## Quiz attempt badge normalization (2026-08-11)

- Moodle quiz detail responses now distinguish an authoritative empty attempt
  list from an unavailable attempt endpoint. An empty list maps to `Chưa làm`;
  finished, in-progress, overdue, abandoned, and unknown non-empty attempt
  states receive explicit normalized progress states.
- `DataOrchestrator` promotes that normalized state to the existing activity
  status field, while the dashboard badge presenter keeps assignment wording
  unchanged and renders quiz-specific labels.
- A live read-only check against the reported quiz confirmed the original API
  response contained zero attempts while the previous UI retained `unknown`.
  Regression coverage now includes empty/error responses, all known attempt
  states, data-layer promotion, and badge wording.
- Verification: 61 focused adapter/orchestrator/presenter/UI tests pass. Ruff,
  bytecode compilation, and `git diff --check` pass. The full local suite has
  **1293 passed and 25 skipped**; its seven failures are the same baseline
  environment gaps for the optional iOS bridge and diagnostics SDK.

## Native startup frame and Portal daily schedule (2026-08-11)

- Windows now starts Flet with the native host hidden, applies the final
  420×720 geometry, and publishes a branded splash with an animated progress
  ring before importing and constructing the full dashboard. The prior visible
  1280×720 empty Flutter frame is no longer part of the startup lifecycle.
- "Lịch học hôm nay" no longer filters Moodle quiz/assignment deadlines. A
  separate Portal boundary authenticates in memory and reads the verified
  `/lichhoc/ngay` contract from `portal-publicapp.ut.edu.vn`, preserving subject,
  class code, start/end time, periods, room, campus, cancellation, and note.
- An account-scoped atomic cache distinguishes an authoritative empty day from
  missing data. The coordinator fetches when today's cache is absent at app
  open and refreshes while the app is alive at 00:00 and 06:00. The disclosure
  shows explicit loading/auth/error/empty states and derives upcoming,
  in-progress, finished, or cancelled status from the current local time.
- Live verification returned two current-day sessions with complete subject,
  time, room, and campus data and round-tripped the redacted schedule cache.
  Native Windows smoke observed 47 consecutive first-start frames at exactly
  420×720 and captured the branded splash before the dashboard; a second native
  smoke rendered both live sessions in the expanded card. Smoke-owned scripts,
  appdata, logs, and screenshots were deleted before commit.
- The live account identifier and password prefix previously embedded as grep
  markers in an archived implementation plan were replaced with synthetic
  markers; no supplied credential or live room/class identifier remains in the
  tracked tree.
- Verification: **1303 tests passed with 25 skipped**; `ruff check src tests`
  and `git diff --check` passed.

## Windows Burn installer branding (2026-08-11)

- The WiX Bundle now uses the application ICO as `IconSourceFile`, which gives
  the generated bootstrapper EXE, Explorer entry, Programs and Features entry,
  and installer title bar the UTHelper identity instead of the WiX default.
- WixStdBA now uses the application PNG as `LogoFile`, replacing its generic
  content logo. The application ICO was rebuilt as a transparent square,
  multi-resolution resource with 16, 24, 32, 48, 64, 128, and 256 pixel frames.
- A regression contract checks both WiX bindings and the required Windows shell
  icon sizes. A real local WiX 7 Bundle build completed without warnings; shell
  resource extraction and a captured WixStdBA window confirmed the exterior
  EXE icon, title-bar icon, and content logo.
- Verification: **1284 tests passed with 25 skipped** under the same source paths
  as CI; `ruff check src tests` and `git diff --check` passed.

## v2.3.0 minor release preparation (2026-08-11)

- The released `v2.2.12` tree was compared with the integrated `develop`
  branch under Semantic Versioning 2.0.0. This release adds the user-facing
  Portal daily schedule with startup/00:00/06:00 refresh behavior, explicit
  schedule loading states, and room/campus/session status presentation.
- The remaining changes are backward-compatible fixes: branded Windows
  installer surfaces, a correctly sized branded startup frame, and normalized
  quiz attempt badges. No public contract was removed or incompatibly changed.
  The new compatible feature therefore advances the minor version to `2.3.0`
  rather than using another patch or a major release.
- `pyproject.toml` remains the sole authored version source. Release metadata
  resolves `v2.3.0` to monotonic build number `2003000`; runtime and native
  package versions continue to be generated from that source.
- Verification: the complete suite passes **1321 tests with 25 skipped**;
  repository-wide Ruff, bytecode compilation, release tag/build metadata
  validation, and `git diff --check` pass.

## Windows updater verification repair (2026-08-11)

- The updater now passes the selected Windows package path to its metadata
  probes through a process-scoped environment variable instead of relying on
  PowerShell's empty `$args` collection. Literal paths containing spaces or
  metacharacters therefore cannot change the command text.
- Windows PowerShell probes receive only the native Windows PowerShell module
  root, preventing an inherited PowerShell 7 `PSModulePath` from loading an
  incompatible `Microsoft.PowerShell.Security` module. MSI property reads also
  suppress the COM `Execute` return value so product fields remain scalar.
- Schema 3 pinned Windows and Android packages are eligible for the verified
  in-app handoff; unsigned iOS sideload releases remain manual-only. Download
  and failure states now replace the stale "version ready" banner copy with an
  explicit progress or retry message.
- A live, non-installing probe downloaded the public 46,878,720-byte
  `UTHelper-2.3.0.msi`, verified its hash, pinned signer fingerprint,
  timestamp, product version, x64 template, and upgrade code, then exercised
  the coordinator through `checking -> update_available -> downloading ->
  download_progress -> ready_to_install`. The installer launcher was not
  invoked before confirmation.
- Verification: **1325 tests passed with 25 skipped**; repository-wide Ruff,
  bytecode compilation, focused live package verification, and
  `git diff --check` pass.

## v2.3.1 updater hotfix preparation (2026-08-11)

- The v2.3.0 production updater can discover and download its release package,
  but the Windows metadata probe rejects it before the explicit install
  confirmation. The compatible verifier repair therefore increments only the
  patch component from `2.3.0` to `2.3.1` under Semantic Versioning.
- `pyproject.toml` remains the sole authored version source; release metadata
  resolves `v2.3.1` to monotonic build number `2003001`.
- This is a production hotfix branched from `main`. The same `hotfix/2.3.1`
  branch must merge into both `main` and `develop` before the protected main
  result is tagged.

## Cross-platform interaction performance (2026-08-11)

- Navigation now mounts only the active Flet view instead of keeping Dashboard,
  Detail, Calendar, Grades, and Settings in the Flutter tree simultaneously.
- Collapsed Settings groups lazily attach their body controls. The measured
  Settings tree dropped from 43.3 KiB / 415 controls to 8.6 KiB / 74 controls;
  the active-host navigation patch is 8.3 KiB on the Windows 11 benchmark host.
- Python-driven decorative pulse/shimmer repaint loops were removed, countdown
  scheduling no longer wakes every second, and mobile detail prefetch is capped
  at two workers to protect old Android CPUs.
- Fresh Moodle data is rendered before cache/native notification follow-up;
  cache persistence now runs off the Flet event loop. The fixed startup-frame
  delay was reduced from 600 ms to 50 ms.
- Added `scripts/measure_ui_performance.py` and
  `docs/testing/cross-platform-performance.md` with budgets and the required
  Windows 10/11 plus weak/strong physical Android validation matrix.
- Verification: **1327 tests passed with 25 skipped** in the project virtualenv;
  repository-wide Ruff, the UI protocol budget script, and `git diff --check`
  passed. A local two-ABI APK build reached Gradle `assembleRelease` but did not
  complete within the 10-minute bound; all owned Gradle/Python processes and
  the ignored 0.13 GB worktree build directory were removed. Physical Android
  frame-time validation remains required because no ADB/device is available on
  this host.

## Bounded Android release build resources (2026-08-12)

- A canonical local `scripts/build_android.ps1 -Target apk` retry reproduced a
  Gradle daemon crash on the 16 GB Windows host. The generated Flet template
  reserved an 8 GiB Gradle heap, 4 GiB metaspace, and a separate 8 GiB Kotlin
  daemon; the JVM crash report showed only 582 MiB physical RAM and 1.49 GiB
  pagefile remaining when a 1.56 GiB native allocation failed.
- The Android build entry point now rewrites generated `gradle.properties`
  before both retry and final packaging: Gradle heap is capped at 3 GiB,
  metaspace at 1 GiB, workers at two, Kotlin compilation runs in-process, and
  incremental caches remain disabled for the C:/E: cross-drive build.
- The complete two-pass native-patched build then exited 0. The final
  `build/apk/UTHelper.apk` is 163,635,530 bytes, has a valid ZIP and APK v2
  signature, includes `arm64-v8a`, `armeabi-v7a`, and `x86_64`, declares
  package `com.uthelper.uthelper`, version `2.3.1`, min/target SDK 24/36, an app
  icon resource, and all required notification/background-sync receivers.
- This local smoke artifact uses the Android debug certificate and build code
  1; production signing and canonical build code remain the release workflow's
  responsibility. No install/runtime test was performed because ADB reported
  no connected Android device.

## Visible Windows autostart defaults (2026-08-12)

- New installations now default to `START_WITH_WINDOWS=true` and
  `START_MINIMIZED=false`, so a normal Windows sign-in launches UTHelper with
  its compact branded window visible instead of silently placing it in the
  tray.
- The Windows autostart backend is applied once on first launch and the result
  is durably marked. Existing installations with an explicit enabled/disabled
  preference are migrated as already handled, so an upgrade cannot re-enable a
  choice the user previously turned off. Transient unavailable/error states
  remain unmarked and are retried on a later launch.
- `main.py` now loads the persisted start-minimized preference before deciding
  whether to publish the startup screen. Explicit users who still prefer tray
  startup retain that behavior.

## Repository README information architecture (2026-08-12)

- Reviewed the current top-level documentation against the README structure of
  mature repositories including VS Code, Kubernetes, Rust, and Flask. Their
  root documents use plain headings, establish project scope early, provide a
  short development path, and delegate operating detail to maintained guides.
- Preserved the UTHelper logo, title, workflow badges, and metadata badge rows.
  Replaced only the colloquial emoji tagline in the hero, then removed emoji
  decoration from headings, tables, CI descriptions, warnings, and the footer.
- Reorganized the body around product scope, supported platform status, source
  installation, contributor checks, package entry points, architecture
  boundaries, security, documentation, and licensing. Removed the empty
  screenshot placeholder, stale checklist roadmap, duplicated release runbook,
  and performance/feature claims that lacked stable evidence.
- Corrected the license description from open source to source-available under
  PolyForm Noncommercial, and made the independent, unofficial relationship to
  UTH explicit. All local README links resolve to tracked repository content.

## Activity status hydration and badge consistency (2026-08-12)

- Root-cause analysis of intermittently missing `Chưa nộp` / `Chưa làm`
  badges found that the authoritative activity feed was persisted before
  background detail hydration. Enriched status existed only in RAM, so the
  next cold start restored mostly `unknown` states. A real account-scoped cache
  contained 34 activities but only three known statuses, matching the mixed
  cards reported in the UI.
- Submission and attempt states now cross the data/UI boundary in one canonical
  vocabulary. Known Moodle English/Vietnamese aliases are normalized while an
  unavailable or future server state remains `unknown`; the app never invents
  a negative completion state from an API failure. The old substring fallback
  that could misread `Not submitted` as `submitted` was removed.
- Completed prefetch results are merged through the refresh coordinator and
  saved as a local cache update without moving the authoritative server-sync
  cursor. Cold starts immediately hydrate incomplete cached cards in the
  background. Cancellation and generation guards prevent an older prefetch
  from overwriting a newer refresh.
- Activity-card reuse now fingerprints all visible status inputs, including
  `details.status_data`, instead of only ID/deadline/top-level status. Enriched
  details therefore repaint the badge without disabling card recycling.
- A read-only live sweep hydrated all 34 current activities: five resolved to
  `submitted`, 28 to `not_submitted`, and one future assignment correctly
  remained `unknown` because Moodle exposed no submission state. Its opening
  time still produced an explicit `Chưa mở`/`Sắp mở` badge, so all 34 cards had
  a truthful visible state without inventing completion data. Focused
  lifecycle, persistence, alias, filtering, and race coverage passes **169
  tests**. The available-environment suite passes **1325
  tests with 25 skipped**; repository-wide Ruff, bytecode compilation, and
  `git diff --check` pass. The full shell baseline retains seven unrelated
  failures because the optional iOS bridge and diagnostics SDK are not
  installed.

## Adaptive dashboard filter menus (2026-08-12)

- Replaced three separately assembled dashboard popup menus with one reusable
  `AdaptiveFilterMenu` and immutable `FilterMenuOption` model. Urgency,
  activity-type, and course filters now share selection, count, ellipsis,
  accessibility, motion, and theme-refresh behavior while filtering policy
  remains in `AppController`/`FilterService`.
- Windows keeps an anchored `PopupMenuButton` with checked 48-pixel rows,
  bounded geometry, hover/ink feedback, explicit semantics, a 180 ms native
  open transition, and an animated disclosure arrow. Android/iOS render the
  same model in a safe-area, draggable, scrollable `BottomSheet` with 52-pixel
  list rows and selected-row tinting.
- Dynamic course options fall back to `all` if a course disappears. Structural
  option signatures skip unchanged rebuilds; a 21-option benchmark measured
  about 0.002 ms for an unchanged update, 1.13 ms for a changed desktop update,
  and 0.021 ms for a changed mobile-model update on the Windows test host.
- The design and research decision log is maintained in
  `docs/archive/designs/2026-08-12-adaptive-filter-menu-design.md`. Focused
  component/controller/filter/race coverage passes **112 tests**; the
  available-environment suite passes **1336 tests with 25 skipped**. Desktop
  popup and mobile-sheet control trees both serialize through a real Flet
  session. Repository Ruff, bytecode compilation, UI protocol budgets, and
  `git diff --check` pass. The full shell baseline retains the same seven
  unrelated optional iOS bridge/diagnostics SDK failures.

## Runtime diagnostics and mobile Back navigation (2026-08-12)

- Audited the user-owned `logs/app.log`. All repeated production UI failures
  resolved to one Settings path: `_update_drp_options()` read `Control.page`
  from a lazily mounted course list, which Flet rejects until that expansion
  body is attached. The redundant child update was removed; the mounted parent
  update remains the single publication point. A separate `Session closed`
  shutdown race is now treated as a successful native window teardown.
- Pytest had been importing `src.main` and binding the real AppData rotating
  handler, mixing synthetic network, cache, upload, and rollback failures into
  the user's runtime log. Test collection now sets an explicit test mode before
  that import, while the logging ownership test clears it inside its isolated
  subprocess. Normal packaged/source startup behavior is unchanged.
- `Page.run_task()` callbacks now execute through one guarded controller
  boundary. Unhandled UI task exceptions are forwarded to the diagnostics
  runtime instead of escaping only through `concurrent.futures`; the real
  asyncio loop is also attached. A newly durable consented report schedules an
  immediate single-worker delivery pass, and a privacy-safe warning records
  unconfigured or unconfirmed delivery without exposing DSN/report contents.
- The release-environment public DSN was verified without printing it. A
  synthetic, allow-listed report sent through the application transport was
  confirmed by Sentry ingestion with HTTP 200. Local source config was updated
  from the same environment-scoped GitHub variable; this asset remains ignored
  and is not committed. The declared `sentry-sdk` dependency was also installed
  into the interpreter that owns the local Flet CLI, eliminating the source-run
  `sdk_unavailable` state.
- Android/iOS now set the root Flet `View` to require pop confirmation. System
  Back first closes Settings (including its unsaved-change dialog), Detail,
  Calendar, or Grades and cancels the native pop; only Back from Dashboard is
  confirmed to the OS. `on_view_pop` remains as the stacked-View/AppBar
  fallback.
- Focused diagnostics, Settings, navigation, lifecycle, submission, and tray
  coverage passes **180 tests**. The available-environment suite passes **1381
  tests with 25 skipped**; repository Ruff, bytecode compilation, and
  `git diff --check` pass. The full shell baseline retains one environment
  failure for the optional iOS bridge; both the SDK transport tests and the
  real Sentry probe now pass.

## Filter legibility, Sentry contexts, and Settings policies (2026-08-12)

- Fixed the adaptive-filter trigger's collapsed flex layout. Desktop menus stay
  anchored below their buttons, use a distinct background/outline/elevation,
  and expose full labels through tooltips. The reusable course variant allows
  two-line rows and a wider popup; mobile uses the same two-line label policy.
- Expanded the diagnostics allow-list with bounded OS build, device class, CPU
  count, RAM class, and display class. The Sentry event now uses standard OS,
  runtime, app, and device contexts while continuing to reconstruct the event
  from scratch without user, request, URL, credential, Moodle/Portal, IP, raw
  log, breadcrumb, replay, or stable-device fields.
- Empty frame collections now omit `stacktrace`, fixing Sentry's invalid empty
  `exception.values.0.stacktrace.frames` processing error. Diagnostics defaults
  to enabled for new and legacy-undecided settings; an explicit disabled choice
  remains authoritative and clears the owned queue through the existing live
  consent boundary.
- Removed the first-run crash-consent popup. Privacy Settings now contains only
  the enabled/disabled diagnostic choice plus a dedicated “Điều khoản sử dụng &
  quyền riêng tư” entry that opens a scrollable notice. Login remains unchanged
  and has no policy checkbox.
- Added maintained Terms and updated the public privacy contract, README, docs
  index, design decision log, and governance coverage. The available-environment
  suite passes **1377 tests with 25 skipped**; focused post-theme UI coverage
  passes **108 tests**. Repository Ruff, bytecode compilation, and
  `git diff --check` pass.

## Semantic theme and contrast audit (2026-08-12)

- Audited GUI color assignments across startup, dashboard, filters, schedule,
  calendar, detail/submission, grades, login, and Settings. Replaced fixed white
  foregrounds, fixed grade colors, popup shadow/scrim values, calendar selection
  colors, update-banner colors, and checkbox checks with semantic roles.
- Added `Material Graphite`, a neutral layered dark theme derived from Material
  role-based color guidance. Expanded the runtime contract with elevated surface,
  strong outline, matching filled-control foregrounds, update, scrim, and shadow
  roles and mapped them into Flet's `ColorScheme`.
- Corrected live theme propagation for the mounted update banner, submission
  actions, diagnostic notification controls, and every static/dynamic element in
  the Today Schedule panel. The startup splash now honors the selected theme; the
  boot-failure screen remains intentionally independent.
- Rebalanced semantic colors in all existing presets. Automated WCAG AA checks now
  require at least 4.5:1 contrast for small text on page/card surfaces and for all
  filled semantic control pairs. Custom solid colors receive a computed accessible
  foreground.
- Maintained design rules and official research sources are recorded in
  `docs/design/theme-system.md`. Physical-device keyboard, screen-reader, text-scale,
  and OLED/LCD validation remains a release-candidate responsibility.
- The complete application/extension suite passes **1419 tests with 25 skipped**;
  Ruff, bytecode compilation, semantic contrast governance, and `git diff --check`
  pass.

## Compact dashboard filter correction (2026-08-12)

- Removed the separate overdue checkbox because “Quá hạn” is already a first-class
  urgency-menu option. The dashboard now has one unambiguous control for urgency,
  and the three fixed triggers fit the supported compact 360/420-pixel layouts
  without a hidden horizontal-scroll affordance.
- Fixed collapsed trigger labels by assigning the text a deterministic width inside
  `PopupMenuButton`/`Semantics`; Flet's nested flex constraint could previously
  reduce even short labels such as “Tất cả” to an ellipsis.
- Overdue cards remain absent from the default active view, but their real count is
  always exposed beside “Quá hạn” in the urgency menu. Selecting that option is the
  single path that reveals overdue cards; legacy `INCLUDE_PAST_DUE` values no longer
  override dashboard filter state.
- The complete application/extension suite passes **1420 tests with 25 skipped**;
  Ruff, bytecode compilation, and `git diff --check` pass.

## Flet filter-trigger renderer regression (2026-08-12)

- A real Flet 0.86.x renderer probe isolated the remaining clipped filter labels
  from width, ellipsis, `PopupMenuButton`, and `Semantics`. The failure required
  `Container.padding`, `ink=True`, an event handler, `animate`, and a fixed trigger
  height together.
- In that Flet frontend path, the inner InkWell container and outer
  AnimatedContainer both apply the same padding. A 40-pixel trigger with 8-pixel
  vertical padding therefore left only 8 pixels for text, rendering mostly
  Vietnamese diacritics. Removing only trigger-level animation restored the full
  labels in the renderer probe.
- Ripple, hover feedback, animated disclosure arrows, and popup/bottom-sheet motion
  remain enabled. A regression test prevents reintroducing the unsafe property
  combination until the upstream renderer path changes or padding is moved into a
  separately verified child.
- The corrected three-trigger row was captured successfully through a real Flet web
  renderer at 420 pixels. The complete application/extension suite passes **1421
  tests with 25 skipped**; Ruff, bytecode compilation, and `git diff --check` pass.

## Cross-platform UI profile override (2026-08-12)

- Added `UTHELPER_UI_PLATFORM=android|ios|desktop` as a presentation-only developer
  override. Runtime `IS_*` flags remain authoritative for native capabilities;
  separate `UI_*` flags select SafeArea, adaptive filter menus, terms sizing, and
  mobile/desktop Settings composition.
- `detect_platform()` now uses Flet's page platform only as the default presentation
  profile while keeping Python-host runtime capabilities immutable. Invalid override
  values are ignored with a bounded log
  message that does not echo environment contents. Device diagnostics display both
  runtime flags and the effective UI profile.
- The usage and safety boundary are maintained in
  `docs/guides/ui-platform-preview.md`. Android/iOS UI on Windows keeps Windows tray,
  update, notification, window, and background capabilities; native behavior still
  requires a physical device or emulator.
- A full application smoke at a 390×844 Android viewport rendered the mobile profile
  through the real entrypoint while retaining the Windows runtime. The complete
  application/extension suite passes **1427 tests with 25 skipped**; Ruff, bytecode
  compilation, and `git diff --check` pass.

## Compact mobile filter sheets and Back verification (2026-08-13)

- Mobile filter sheets now calculate their height from the title and option rows,
  capped at 72% of the viewport (and 560 logical pixels) for long course lists.
  This removes the accidental full-screen sheet while preserving bounded scrolling.
- Replaced malformed `#RRGGBBAA` color concatenation with Flet color helpers and
  shared semantic theme tokens. Mobile selected/hover states now use the same
  `SURFACE_HOVER` treatment as the anchored desktop menu.
- Re-audited the single-root mobile Back policy: Settings, detail, calendar, and
  grade overview consume Back and return to Dashboard; Back at Dashboard is allowed
  to leave the root view, matching normal Android behavior. Tests cover every child
  view and the Dashboard fall-through. Native emulator verification was unavailable
  because `adb` is not installed in the current environment.
- A real 390×844 Flet web smoke confirmed the five-option urgency sheet wraps its
  content instead of filling the viewport. The complete application/extension suite
  passes **1430 tests with 25 skipped**; Ruff, bytecode compilation, and
  `git diff --check` pass.
- Filter triggers now share the schedule disclosure language: a right-facing rounded
  chevron when closed and a 90-degree downward rotation while open. This replaces
  the incorrect 0.5-radian tilt. Desktop open/cancel and mobile open/dismiss states
  are covered by regression tests and a real 390×844 renderer smoke.

## Detail deadline panel live-theme repair (2026-08-13)

- Fixed the deadline summary panel retaining its startup theme after a live theme
  switch. Its refresh path navigated the layout using a stale numeric child index;
  an error banner had shifted the detail container, and the resulting exception was
  swallowed by a broad compatibility guard.
- Detail header, divider, deadline labels, and summary surface now have stable control
  references updated directly by `update_theme()`. The submitted-files accent border
  also uses Flet's opacity helper instead of ambiguous eight-digit color concatenation.
- Regression coverage switches an already-constructed Detail view from dark to light
  and verifies that inserting another layout control cannot break theme propagation.
- A real 390×844 Flet renderer smoke opened a cached quiz detail under the light
  theme and confirmed the deadline panel, quiz information card, divider, labels,
  and browser CTA use one coherent palette. The complete application/extension suite
  passes **1432 tests with 25 skipped**; Ruff, bytecode compilation, and
  `git diff --check` pass.

## Live-theme propagation hardening (2026-08-13)

- A repository-wide audit found the same lifecycle defect beyond the deadline panel:
  Flet controls retain the concrete color string present when they are constructed,
  while `apply_theme()` changes only the shared semantic tokens. Controls created or
  rebuilt after a switch therefore looked correct, but mounted, collapsed, cached,
  or detached controls could keep the previous palette. This explains why the issue
  depended on navigation order and appeared intermittent.
- Added a bounded semantic-color refresh that traverses public control children and
  style values without entering Flet's private serialization graph. Dashboard,
  Settings (including collapsed and detached controls), Detail and its dialogs,
  Calendar month/week states, and Grade overview now remap their previous semantic
  palette before applying view-specific state colors.
- Replaced remaining layout-index theme updates with stable references in the
  dashboard, Calendar, Grade overview, and Detail view. Theme refresh no longer
  depends on an optional banner or another child preserving a numeric position, and
  exceptions can no longer silently leave a partially updated surface in these paths.
- Replaced every remaining UI `#RRGGBB` plus two-digit-alpha concatenation with
  `Colors.with_opacity()`. Flet 0.86 interprets eight-digit hex as `#AARRGGBB`, so the
  previous construction could turn selected and hover states into unrelated colors.
  A source contract test prevents this pattern from returning.
- Corrected the live-theme regression test to use the real `steel_light` preset; the
  former nonexistent `paper_light` name silently selected the dark fallback and
  could not prove a dark-to-light transition. New tests cover nested style remapping,
  opacity preservation, collapsed Settings controls, and hidden Calendar/Grade
  states.
- Theme-selector preview cards are explicitly excluded from semantic remapping. Each
  preview is a fixed visualization of its own preset rather than part of the active
  application theme; changing the selected theme must only change selection state,
  never recolor another preset's surface, gradient, swatches, or labels. Regression
  coverage switches through dark, light, and teal presets and verifies every card's
  complete palette. Because the global preview callback runs after Settings' local
  repaint, the selector also restores every preset surface, gradient, swatch, and
  label after that callback; local exclusion alone was insufficient. A real Flet web
  smoke selected Ocean Teal and confirmed that Graphite, Midnight, and Ocean retained
  distinct palettes. The complete application/extension suite passes **1438 tests with 25
  skipped**; Ruff, bytecode compilation, and `git diff --check` pass.

## Calendar period swipe navigation (2026-08-13)

- Replaced the mounted month/week grid with a reusable three-slot `PageView` whose
  center page is the current period and whose adjacent pages are the previous and
  next month or week. After a completed transition, the data anchor advances once,
  the three pages are rebuilt, and the pager recenters without an infinite page list.
- Native touch scrolling remains owned by `PageView`. Desktop adds a mouse-only,
  thresholded horizontal drag detector over the month grid or week strip; clicks,
  short drags, the selected-day detail panel, Today, mode switching, and header arrows
  retain their existing behavior through one navigation pipeline.
- Added guards for rapid repeated requests and pager recenter events. Period pages
  keep absolute dates, refresh all three slots when data or theme changes, and retain
  the previous urgency dots/count badges and week-cell states.
- Real 390×844 Flet renderer checks moved August to September with mouse drag and
  week 33 to week 34 on the week strip. Renderer testing also exposed and fixed an
  unbounded-height `PageView` error before completion. Native Android emulator
  verification remains unavailable because `adb` is not installed in this environment.
  The complete application/extension suite passes **1461 tests with 25 skipped**;
  Ruff, bytecode compilation, and `git diff --check` pass.
- Follow-up interaction testing exposed a stale-frame ordering defect: the legacy
  detached grid called `page.update()` before the mounted pager was rebuilt. A mode
  switch therefore published the new header with the old grid, while the next input
  accidentally flushed the pending pager state; date selection likewise refreshed
  the detail list but not the mounted cell. Period state and controls are now prepared
  before the single published frame, and mounted pages are repainted directly on date
  selection. Mouse and touch taps responded within the 150 ms renderer checkpoint,
  and month dragging still advanced after the repair. The complete suite now passes
  **1464 tests with 25 skipped**.
- A nine-preset Calendar theme audit found a semantic-role collision during live
  switching: when a source preset reused one RGB value for two roles (Monokai uses
  the same yellow for accent and warning), generic color replacement could not infer
  whether a mounted value represented selection or urgency. The active month/week
  pages are now repainted from their calendar state after semantic traversal, and
  each month page retains explicit weekday-label references so T2–T7 and CN are
  restored to secondary/critical roles. Sequential dark/light renderer checks showed
  correct selected, today, critical, safe, divider, header, and mode-toggle colors;
  the complete suite passes **1465 tests with 25 skipped**.
- Removed the residual dashboard filter gap left by the retired overdue checkbox.
  The three adaptive triggers now consume the available row width with a responsive
  `4:4:5` flex ratio, keeping Mức độ and Tất cả readable while reserving more room
  for Môn học. Trigger internals expand with their allocated slot, but desktop popup
  constraints remain independent, so menus still anchor directly below their source
  button. Real 390 px and 430 px render checks covered mobile layout, full Vietnamese
  labels, and the anchored desktop popup; the complete suite passes **1467 tests with
  25 skipped**.

## Today schedule spotlight and disclosure (2026-08-13)

- Replaced the collapsed inline Portal schedule with a glanceable dashboard spotlight.
  It selects an in-progress class first, otherwise the earliest upcoming class, skips
  cancelled/finished sessions, advances at time boundaries without another network
  request, and reports completion when no relevant class remains.
- Split time, room, and campus into independent wrapping lines. The card content opens
  the spotlight class directly, while its 48 px action row opens every class for the
  day in chronological order, including finished and cancelled context.
- Added one adaptive disclosure surface: a bounded, safe-area-aware bottom sheet for
  Android/iOS presentation and a dialog for desktop. List rows drill into class detail
  within the same surface; explicit and system Back handling returns detail to its
  parent list or closes a direct-detail surface before any dashboard child view.
- Open schedule surfaces rebuild from semantic theme roles during live theme changes,
  and an open detail keeps its selected class while the dashboard spotlight advances.
  The CI-equivalent application/extension suite passes **1478 tests with 25 skipped**;
  focused Ruff checks and `git diff --check` pass.
- Follow-up real-render review found that `AlertDialog` defaults to
  `ClipBehavior.NONE`, so its full-background content painted square pixels over the
  rounded top corners. The dialog and its inner surface now share an 18 px radius and
  anti-alias clipping. Class detail now uses one full-width information card with a
  consistent 17/16/12/11/10 px type scale, separate time, room, and campus rows, and
  no redundant second status block.
- Closing detail previously called `page.pop_dialog()` before clearing its internal
  state. Flet can synchronously route that pop through the shared Back callback, which
  still saw an open list-origin detail and repainted the list while closing. Cleanup
  now happens before the native pop; a re-entrant callback regression test verifies
  that X closes once and cannot reopen the schedule surface. The complete suite now
  passes **1481 tests with 25 skipped**.

## THNN Integration (2026-08-20)

- Triển khai tính năng lấy bài tập từ thnn.ut.edu.vn thông qua đăng nhập session và Moodle AJAX.
- Bổ sung `login_session` và `call_ajax_api` cho `MoodleClient` (`src/core/client.py`).
- Cập nhật `DataOrchestrator._fetch_via_ws_api` (`src/core/data_orchestrator.py`) để đồng bộ dữ liệu THNN vào các mốc 0h, 6h, 12h, có fallback tải mới nếu app mở muộn, sử dụng catch-up logic để tối ưu hóa hiệu suất và tránh gây đăng xuất.
- Đổi mới model `Assignment` và helper `ws_events_to_assignments` (`src/models.py`, `src/core/ws_functions.py`) để chứa thuộc tính `site_identity` nhận biết bài tập thuộc portal nào.
- Refactor `AssignmentDetailView` (`src/gui/components/detail_view.py`) nhằm vô hiệu hóa các nút chức năng thao tác file (Upload/Submit/Delete) cho bài tập từ THNN, thay bằng thông báo "Chưa hỗ trợ nộp bài trực tiếp. Vui lòng mở bằng trình duyệt." kèm CTA chuyển hướng.
- Tạo mới scraper (`src/core/html_scrapers.py`) để bóc tách thông tin trạng thái bài nộp qua HTML nếu không có quyền AJAX.
- Verification: Tests related to `DataOrchestrator` pass. Clean code & gitflow compliance ensured.

## Cross-platform reliability and performance hardening (2026-08-21)

- Corrected supplemental Moodle assignment status from `submitted` to `unknown`
  without adding per-assignment status requests. Courses assignment merge now
  matches existing activities only on the Courses origin, so equal numeric course
  module IDs from THNN and Courses remain separate and cannot exchange metadata.
- THNN calendar export now uses a bounded 2 MiB read and validates HTTP status,
  final origin/path, content type, and the complete VCALENDAR envelope. Invalid or
  stale-auth responses get one forced-session retry and preserve the last-known-good
  activities and successful timestamp.
- Description images now download in 64 KiB chunks with an 8 MiB cap, image MIME
  validation, temporary-file cleanup, and atomic publication. The entire cache call
  runs outside the Flet event loop. A controlled 406.2 ms slow response retained 27
  heartbeat ticks with a 16.3 ms maximum gap; a logical 32 MiB response peaked at
  0.26 MiB traced allocation, published no file, and retained the online fallback.
- Detail prefetch cache writes are generation-owned. Cancellation polls at 50 ms,
  cancels queued futures, and returns without waiting for running network I/O; a
  blocked-worker benchmark returned in 0.1–51.0 ms for one to four workers, while
  late workers could not repopulate a cleared cache. Stale controller epochs no
  longer hide the active loading indicator.
- Calendar opening now builds the real period pager once rather than calling
  `update_data()` and `show()` back-to-back. Under Flet 0.86.5, pager seeds per open
  fell from 2.0 to 1.0; median Python open time changed from 29.2 to 11.6 ms for 100
  distributed activities and from 222.1 to 100.8 ms for 500 same-day activities.
  These are Python/control-tree measurements, not Android frame-time or ANR proof.
- Corrected the notification tap regression test to await the existing async Flet
  callback. Removed an orphaned conflict marker and duplicate imports; no diagnostic
  executor redesign or THNN coordinator was added because benchmark evidence did
  not justify those broader changes.
- Verification: **1489 tests passed with 25 skipped** using the extension source on
  `PYTHONPATH`; Ruff 0.16.4, bytecode compilation, repository governance, the UI
  protocol performance script, and `git diff --check` pass. Physical Android frame
  validation remains outside this host-only benchmark.

## v2.4.0 performance release preparation (2026-08-28)

- The performance branch contains backward-compatible user-facing features and
  reliability improvements after the production `v2.3.1` hotfix, including
  Academic Radar, THNN activity integration, cross-platform navigation/UI work,
  and the updater hardening recorded above. Under Semantic Versioning this is a
  minor release, so the canonical application version advances to `2.4.0`.
- `pyproject.toml` remains the only authored application version. The Settings
  hub and desktop version badge read `APP_VERSION`; runtime assets and native
  package identities continue to be generated from the same source. The derived
  Android build number for `2.4.0` is `2004000`.
- This worktree is still a topic branch and is not a production release source:
  it must be reviewed and merged into `develop`, promoted to `main` with the
  required merge contract, and only then tagged `v2.4.0` after the protected
  release checks and external GitHub governance checks pass.

## Detail countdown refresh, immediate startup sync, and late submission grouping (2026-09-11)

- **Issue 1 (DetailView Countdown Freeze)**:
  - `ViewManager.show_detail` preserves the native Flutter scroll position by keeping `dashboard.visible = True` in the background.
  - In `AppController._countdown_loop_async`, extracted `_refresh_visible_countdown_views` prioritizing `if self.detail_view.visible:` first, so `DetailView.refresh_countdown()` reliably ticks every minute in real time.
  - Regression test added in `tests/test_detail_countdown_refresh.py`.

- **Issue 2 (Instant Cache Load + Immediate Parallel Moodle API Fetch)**:
  - Cache snapshot continues to render immediately on startup for zero wait time.
  - Concurrent background sync is dispatched right away upon start (`self._load_data_async("startup")`) when credentials exist, setting `force = trigger in ("manual", "startup")` to bypass the 60-second coordinator startup grace.
  - Initial sync status indicator reflects `"Dữ liệu cache · Đang cập nhật..."` while the background network request runs.

- **Issue 3 (Late Submission Cutoff Grouped into Critical & UI Badge Fix)**:
  - Assignments where the original deadline has passed but late submission is still permitted (`is_late_submission_active`) are now grouped into **"Cấp bách"** (`urgency = "critical"`).
  - In `ActivityTimePolicy` and `FilterService`, active late submissions are classified as `urgency = "critical"` instead of regular overdue, ensuring they appear on the home dashboard ("Tất cả mức độ") and in the "Cấp bách" filter.
  - In `gui.core.utils`:
    - Fixed `get_urgency_badge("overdue")` which previously fell through to `("AN TOÀN", C.SAFE)`. It now correctly maps to `("QUÁ HẠN", C.CRITICAL)`.
    - Added `"overdue"` to `urgency_str` and `_URGENCY_DISPLAY_MAP` in `core.display_utils` so that overdue levels are accurately normalized.
    - Updated `get_status_tag` to return `("NỘP MUỘN", C.WARNING)` when late submission is active.
    - Added `get_card_countdown` helper returning `Còn X ngày/giờ nộp muộn` (orange `C.WARNING`) and appropriate progress values for both `ActivityCard` and `DetailView`.
  - In `ActivityCard`, optional rows display submission status (`[ Chưa nộp ]`) and the exact cutoff time (`[ Hạn chót: dd/mm HH:MM ]`), while the card border pulses with critical red glow.
  - Verification: **1600 passed, 25 skipped**; `ruff check src tests` passes with 0 errors.

## Android release packaging for v2.4.0 (2026-09-12)

- **Root Cause of v2.3.1 Artifacts**:
  - `serious_python_android-4.5.1` bundles `src/main/assets/app.zip` inside its plugin cache directory. The `packageApp` Gradle task relies on `SERIOUS_PYTHON_APP` to overwrite this zip from the staged Python app. When `compileall` previously failed due to missing standalone Python in build cache, Gradle skipped updating the zip and fell back to the stale `app.zip` (v2.3.1).
  - Furthermore, `serious_python`'s `runExec` (`package_command.dart`) previously suffered from a pipe buffer deadlock on Windows by draining `stdout` while leaving `stderr` undrained during multi-arch `pip install`.
- **Resolution**:
  - Patched `runExec` in `package_command.dart` to drain `proc.stderr` asynchronously in parallel with `stdout`.
  - Packaged clean uncompressed `STORED` `app.zip` containing canonical release version `2.4.0` directly into `serious_python_android/android/src/main/assets/app.zip` and staged `build/flutter/build/python-app`.
  - Updated `build/flutter/pubspec.yaml` with canonical release version `2.4.0+2004000`.
  - Executed clean `assembleRelease` producing `build/apk/UTHelper.apk` and `build/apk/UTHelper-2.4.0.apk` (156.87 MB).
- **Verification**:
  - `apkanalyzer manifest application-id`: `com.uthelper.uthelper`
  - `apkanalyzer manifest version-name`: `2.4.0`
  - `apkanalyzer manifest version-code`: `2004000`
  - Internal `assets/app.zip` -> `assets/release-version`: `2.4.0`
  - `ruff check src tests`: all checks passed (0 errors).
  - `pytest tests -q --tb=short`: **1600 passed, 25 skipped**.

## Native build compatibility hotfix v2.4.1 (2026-10-27)

- Fresh Android and iOS CI builds at the `v2.4.0` source failed while compiling
  current `jni_flutter` and `shared_preferences_android` generated bindings:
  they require JNI 1.1, while the Flet 0.86.5 template overrides JNI to 1.0.0.
- Set the supported `tool.flet.flutter.pubspec.dependency_overrides.jni` source
  configuration to the exact `1.1.0` version. This follows the upstream remedy
  documented in <https://github.com/flet-dev/flet/issues/6919> and applies to all
  native builds without editing generated Dart code or relaxing verification.
- Preserve the existing `v2.4.0` tag and use patch version `2.4.1` (native build
  number `2004001`) for the corrected build source. Native success and release
  publication must be confirmed by the protected workflow.

## Môn học / Courses & THNN Unified Workspace (2026-11-17)

- **Scope & Boundaries (`feature/courses-tab`)**:
  - Kept `core/courses/*` pure of `gui` imports (`models`, `shortname_parser`,
    `cache_store`, `preview_cache`, `providers`, `catalog_service`,
    `archive_service`, `document_converter`, `local_preview_server`).
  - Added `src/gui/components/courses/adaptive_nav.py` (`AdaptiveNavShell`,
    `NAV_DESTINATIONS`, `RAIL_BREAKPOINT = 600`, `RAIL_WIDTH = 88`) coordinating
    the 5-tab `NavigationBar` (`< 600px`) and `NavigationRail` (`>= 600px`).
  - Added `src/gui/controllers/courses_coordinator.py` (`CoursesCoordinator`)
    to decouple `AppController` from `PreviewFileCache`, `ArchiveService`,
    `LocalPreviewServer`, `DocumentReaderView`/`ArchiveExplorerView` overlays,
    optional `UthQuizWebView` fallback, `FilePicker().save_file`, and safe
    external launch guards (routing executable extensions to Save As).
  - Updated `src/gui/view_manager.py` (`show_courses`, destination sync,
    `courses_view` origin tracking behind `detail_switcher`),
    `src/gui/components/desktop_window_header.py` (optional maximize button),
    `src/main.py` and `src/gui/app_controller.py` (resizable `1120x760` desktop
    bounds, `on_resize` responsiveness, `RAIL_WIDTH` filter menu offset,
    `Ctrl+K`/`/`/`Esc` shortcuts, `_navigate_back` priority, theme propagation,
    and disconnect cleanup), and `src/gui/components/settings_view.py`
    (cache stats and cleanup for `PreviewFileCache` and `courses_catalog_*` /
    `course_tree_*` / `courses_cache_*`).
- **Verification**:
  - Added `tests/test_courses_app_integration.py` and updated
    `tests/test_desktop_window_header.py` and `tests/test_startup_visibility.py`.
  - `python -m pytest tests -q --tb=short`: **1785 passed, 25 skipped**.
  - `ruff check src tests`: all checks passed (0 errors).

## Môn học V2: Native Readers, Authenticated In-App WebView & Pane-3 UX (2026-11-17)

- **Scope & Boundaries (`feature/courses-tab`)**:
  - **Dependencies (`pyproject.toml`)**: Added `pypdf>=6.9.0`, `xlrd>=2.0.2`, `olefile>=0.47` to base dependencies; `webview2-Microsoft.Web.WebView2.Core==3.2.1` + `pypdfium2>=5.9.0` to `windows` / `[tool.flet.windows]`; `flet-webview==0.86.5` + `pypdfium2>=5.9.0` to `[tool.flet.android]`; `flet-webview==0.86.5` to `[tool.flet.ios]`.
  - **Native PDF & Document Support (`core/courses/*`)**:
    - Created `src/core/courses/pdf_renderer.py` (`PdfDocumentSession` with `pypdfium2` + `PIL` primary backend and `pypdf` fallback, YCbCr dark-mode luminance inversion, in-PDF text search, outline extraction, and bounded `96 MiB` PNG LRU cache under `preview_cache/rendered_pdf/`; cleanup wired in `SettingsView._do_clear_data_cache`).
    - Extended `archive_service.py` with `.7z` inspection & extraction strictly via `7z`/`7za` (`find_windows_7z_cli`).
    - Extended `document_converter.py` with `DocxRichBlock`, `PptxSlideRich` (inline raster media & tables), and OLE2 `.doc` / `.xls` / `.ppt` support.
    - Extended `providers.py`, `ws_functions.py`, `moodle_service.py`, `client.py`, and `catalog_service.py` with live THNN fixes (JSON-string `core_courseformat_get_state`, `/grade/report/user/index.php` HTML gradebook parsing, `pluginfile.php` resource resolution), session cookie export, form submission helpers, and `CourseActivityService` (`src/core/courses/activity_service.py`).
    - Extended `LocalPreviewServer` with SSRF-guarded `/session/{bridge_token}/{source}/...` reverse proxy (`GET`/`HEAD`/`POST`, `X-Frame-Options` stripping, same-origin HTML link/form rewriting).
  - **Pane-3 Default UX & In-App Views (`gui/components/courses/*`, `CoursesCoordinator`)**:
    - Refactored `CoursesTabView` so all viewers and activities open inside Pane 3 (`_workspace_stack`) by default with Panes 1 & 2 visible, smooth 220ms `width`/`opacity` expand/collapse toggle (`3` <-> `2+3`, `Ctrl+\` / `F11`, `Esc`), overlay disposal on course switch, and `on_tab_hidden()` / `on_tab_shown()` lifecycle hooks in `ViewManager`.
    - Upgraded `DocumentReaderView` (native multi-page PDF reader with 5-page progressive hydration, paginated/filterable Excel `120x40` view, rich DOCX/PPTX), added `CoursesWebViewPane` (`WindowsWebView2Dock` + `flet_webview` + HTML fallback), and added native Pane-3 `AttendanceActivityView`, `GroupActivityView`, `QuizActivityView`, `ForumActivityView`, `RichContentActivityView`, and `PaneAssignmentView`.
- **Verification**:
  - Added `tests/test_courses_pdf_and_legacy_docs.py` and `tests/test_courses_activities_and_webview.py`.
  - `python -m pytest tests -q --tb=short`: **1795 passed, 25 skipped**.
  - `ruff check src tests`: all checks passed (0 errors).

## Theme preview mode synchronization (2026-11-16)

- Theme previews already applied draft colors globally, but `set_page_theme`
  still read the persisted theme name to choose Flet's light/dark mode. When a
  user previewed a light theme before saving, desktop controls could render
  against dark-mode defaults, including a black grade screen.
- `set_page_theme` now accepts an optional theme name. Theme selection, reset,
  and discard pass the active draft/baseline theme so Flet brightness matches
  the semantic palette. Startup and committed-settings flows continue to read
  the persisted theme.
- The cached grade radar card and course list now rebuild their root surfaces
  even while detached, preventing a stale dark card from surviving a light
  theme preview or discard.
- Reopening the cached grade screen now refreshes its theme after it has been
  attached to the desktop page, so Flet sends the updated surface colors.
- Tests and lint were not run. The Python app packaged successfully, but the
  Windows Flutter build stopped because this machine does not currently allow
  the symlinks Flutter requires for plugin builds (Developer Mode is disabled).

## Store distribution M4 — Microsoft Store MSIX, verification, CI and docs (2026-11-20)

- **Scope** (`feature/store-distribution-chplay-msstore`): Features #13/#14 — Microsoft Store (`msstore`) `.msix`
  packaging, verification, CI isolation, and Store submission/privacy documentation. Decision recorded in
  [ADR 0004](../adr/0004-multi-channel-store-and-lts-distribution.md); ADR 0003 now cross-references it and keeps
  the exact 7-asset GitHub LTS release contract (`.aab`/`.msix` are never mixed into it).
- **Packaging**: `scripts/generate_msix_assets.py` (Pillow, deterministic RGBA PNG tiles 44x44 / 50x50 / 150x150 /
  310x150 from `src/assets/icon.png`, `--verify-only` mode); `scripts/package_msix.ps1` now accepts `IdentityName`,
  `Publisher`, `StoreProductId`, `Channel`, `SignMode` (`none` for Partner Center, `test` for self-signed sideload),
  optional `Version` (derived from `pyproject.toml` as `X.Y.Z.0`), validates inputs, stages `distribution-channel.json`
  into the unique per-run MSIX stage (`app/assets` and `data/flutter_assets/assets`) so `src/assets/` is never mutated,
  and always removes stage/verify directories in `finally`. Manifest keeps argument-free `windows.startupTask`
  (`UTHelperAutostart.exe`, `UTHelperStartup`), `runFullTrust`, `internetClient`, and default AppData virtualization.
- **Verification**: `scripts/verify_msix_release.ps1` (PowerShell 5.1 compatible) unpacks via `makeappx`, checks
  Identity/Publisher/4-part Version/x64, capabilities, forbidden `uap10:Parameters`/`unvirtualizedResources`/disabled
  virtualization, PE headers, PNG IHDR dimensions, `distribution-channel.json` (`channel`, allowed keys, product id),
  optionally `-RunWack`, and emits SHA-bound JSON evidence.
- **CI**: new `.github/workflows/build-msstore.yml` (workflow_dispatch + path-filtered PR) builds the Flet Windows
  bundle with the reviewed diagnostics template, packages and verifies the unsigned Partner Center MSIX; `release.yml`
  untouched.
- **Docs**: `PRIVACY.md` (Data Safety summary, per-channel behavior, Android storage `FLET_APP_STORAGE_DATA`, data
  deletion), `TERMS.md` (channel-neutral wording), `guides/windows-packaging.md`, new
  `guides/store-distribution-submission.md` (CH Play, Microsoft Store/WACK/`runFullTrust` justification, LTS, deferred
  Apple App Store roadmap), `docs/README.md` index.
- **Tests**: new `tests/test_msstore_packaging.py` (assets, PS 5.1 AST, real `makeappx` pack/verify, 10 negative
  verifier cases, forged ZIP, invalid params, docs alignment); `tests/test_release_hardening.py` now allows the new
  Store workflow in the `flet build` inventory and asserts its isolation; `tests/test_release_inventory.py` unchanged.
- **Verification**: `pytest tests/test_msstore_packaging.py tests/test_release_hardening.py
  tests/test_release_inventory.py tests/test_architecture_boundaries.py` → 96 passed; MSIX E2E (Tier 1–4 f12/p18/s06)
  pass; `ruff check` on M4 Python files clean; PowerShell AST parse of both scripts clean; workflow YAML parses.
  Live Partner Center upload and WACK execution were not run in this environment.

## Store distribution M5 — final verification, E2E suite and push (2026-11-20)

- **Scope** (`feature/store-distribution-chplay-msstore`): integration of M0–M4 plus the 256-test opaque-box E2E suite
  (`tests/e2e_store_distribution/`, Tiers 1–4); no further `src/` behavior changes beyond one edge-case fix.
- **Commits**: `cf7f2a6` (M0 worktree + hotfix/2.5.1 sync), `4a02dce` (M1 channel + store suppression/UI), `8dd7583`
  (M2 PC/Mobile LTS update fixes), `9075dcf` (M4 MSIX), `71ee99f` (M3 CH Play AAB), `67280d7` (M5 fix), `820086b`
  (M5 E2E suite), plus this log commit.
- **Fix in `src/`**: `AndroidPackageDownloader.has_pending_download()` raised `RuntimeError("Android update release
  version is unavailable")` when queried before any release candidate exists; it now returns `False` (nothing to
  resume) and never touches the native bridge. `download()` still fails closed without a version. Covered by
  `tests/test_android_updates.py::test_pending_download_probe_is_false_without_selected_release`.
- **E2E harness corrections** (no assertion weakened): 10 `f12` tests called `Get-Command -LiteralPath`, which Windows
  PowerShell 5.1 resolves to `ForEach-Object` parameters instead of the script's — replaced by the positional path
  (Tier 1 and Tier 2 helpers). `test_t4_s05` simulated a 2.5.2 MSI while the PowerShell shim reported 2.6.0 so the
  verifier correctly rejected an "MSI identity mismatch"; the test now sets the shim version to the release under test
  (the cold-timeout cache preservation and UAC 1223 recovery then pass against unmodified production code).
  `test_t2_f06_null_update_candidate...` required a non-empty version with no candidate; the provider contract is
  `str | None` (a fabricated version would corrupt the native versionCode check), so it now asserts `None | str`
  and additionally asserts `has_pending_download(...) is False`.
- **Verification**: `python -m pytest tests -q` → **2091 passed, 25 skipped, 0 failed** (includes all 256 E2E tests;
  skips are pre-existing platform/tool gates); `ruff check src tests scripts` → clean;
  `extensions/flet_uth_background_sync/tests/test_package_contract.py` → 13 passed (with the extension `src` on
  `PYTHONPATH`; the package is not pip-installed in this environment); PowerShell 5.1 AST parse of
  `build_android.ps1`, `package_msix.ps1`, `verify_msix_release.ps1` → 0 errors; live smoke:
  `generate_msix_assets.py` generate + `--verify-only` (4 PNGs), `verify_android_release.py --help`,
  `verify_msix_release.ps1` exits 1 on invalid/missing MSIX.
- **Invariants**: no `src/assets/distribution-channel.json` in tree or index (gitignored build artifact); `core`
  has no `gui` imports; `gui` has no `ws_functions` references; `models.py` and `.github/workflows/release.yml`
  unchanged versus `develop` (7-asset LTS contract intact); `urllib` HTTP layer preserved.
- **Not verifiable here**: GitHub Actions `build-android.yml` / `build-msstore.yml` runs, Play Console and Partner
  Center submission, WACK execution, and real-device Android install.
- **Remote**: pushed to `origin/feature/store-distribution-chplay-msstore` (see PR to `develop` per gitflow).

## Store distribution integration regression fixes (2026-11-20)

- Merge `origin/develop` (`a83cd29`) into the store distribution worktree and
  resolve `tests/test_config.py` by retaining both the storage-path tests and
  the class-schedule settings migration tests.
- Register `ClassScheduleAlarmReceiver` in the CH Play manifest. Require it in
  the Android release verifier, update synthetic APK/AAB fixtures, and add a
  regression that rejects an AAB missing the class-schedule receiver.
- Use controlled monotonic clocks in Android observer, tray-close, and
  diagnostics retry tests to preserve timeout assertions across Windows Python
  clock resolutions and floating-point differences.
- Give Tier 3 and Tier 4 MSIX tests unique directories under the workspace's
  `build` directory, preserving the packager's workspace constraint while
  allowing concurrent test runs. Drain cancelled FakePage tasks before closing
  the harness event loop.
- Verification on Windows: full `tests` plus extension package-contract suite
  passed on Python 3.12, 3.13, and 3.14, each with **2143 passed, 36 skipped**.
  Each run includes **256 passing E2E tests**. Six Sentry SDK deprecation
  warnings remain in each run. Ruff (`src tests scripts` and extension tests),
  Python syntax checks, and PowerShell script AST checks passed.
- Signed Android AAB builds, Play Console/Partner Center submission, WACK, and
  device installation were not performed in this verification.

## CI test dependency for MSIX assets (2026-11-21)

- PR #100 failed during test collection because the Ubuntu test matrix did
  not install Pillow, which the MSIX asset tests import as `PIL`. Add
  `pillow>=12.3.0` to the test job, matching the Windows packaging minimum.
- On Windows, test collection from `src/` and all 22 MSIX packaging tests
  passed on Python 3.12, 3.13, and 3.14 with the CI dependencies.
- The next Ubuntu run reached the Windows install E2E scenario and failed
  because the registry module is unavailable on Ubuntu. Treat a missing
  `winreg` as no install-channel marker and retain the existing bootstrapper
  fallback. The failing E2E and a new fallback regression passed locally on
  Python 3.12, 3.13, and 3.14 with `winreg` blocked.

## MSIX runtime test host independence (2026-11-21)

- PR #100's next Ubuntu run failed in the packaged MSIX autostart test because
  it mocked package identity but left the service factory using the Linux host
  platform. Pass `platform_name="win32"` to request the Windows backend.
- Parameterize the test over simulated Linux and Windows hosts. The packaged
  backend and notifier assertions remain active on both hosts.
- Validation from `src/`: the two MSIX host cases plus 16 Windows autostart
  tests passed on Python 3.12, 3.13, and 3.14 (18 passed per version). Ruff and
  the working-tree diff check passed. Ubuntu CI requires the new commit.

## Windows shim fixture platform boundary (2026-11-21)

- PR #100's Ubuntu jobs reached a Store update-suppression test that requested
  compiled Windows executable shims even though it expected zero process calls.
  Observe `subprocess.Popen` directly and fail if a process is launched, so the
  HTTP/coordinator/process suppression assertions execute on every host.
- Guard the shared `windows_shim_env` fixture before constructing native shims
  on non-Windows hosts. Missing compiler errors on Windows still fail normally.
- Validation: the Store suppression test passed on Python 3.12, 3.13, and 3.14
  with the shim compiler deliberately disabled. A simulated Linux fixture call
  skipped before compiler lookup. All 97 Tier 2 tests passed on Windows, with
  Ruff and the working-tree diff check clean. Ubuntu CI requires the new commit.

## Store E2E subprocess keyring isolation (2026-11-21)

- PR #100's Ubuntu matrix failed when the crash-reporting opt-out test saved
  settings in a subprocess without an available keyring backend.
- In `tests/e2e_store_distribution/harness.py`, configure the built-in no-op
  keyring only for isolated subprocesses and give each test a private
  `TMPDIR` for the Linux data path. The opt-out test still checks that saving
  consent clears the pending spool and blocks new reports.
- Reproduced the original failure with the failing keyring backend on Windows.
  With the same parent backend after the fix, all 257 Store E2E tests passed
  on each of Python 3.12, 3.13, and 3.14. A subprocess smoke check confirmed
  the private Linux data path. Ruff passed. Ubuntu CI requires the new commit.

## Settings custom color picker review fixes (2026-11-18)

- Keep the dialog on Flet's `show_dialog()` / `pop_dialog()` lifecycle and only
  pop it when it is open.
- Normalize accepted values to uppercase `#RRGGBB`; invalid values show an
  inline error and leave the dialog open.
- Applying a color invokes the settings field's `on_change` handler so the
  color preview and unsaved-changes state update together.
- Added focused tests for invalid values, normalized Apply and change callback,
  clearing the field error, and avoiding dismissal of a closed dialog.
- `pytest tests/test_color_picker.py -q`: 4 passed. The full suite stopped at
  `test_tray_close_contains_stop_failure_and_reports_join_timeout`; its measured
  `0.2000000000116s` exceeded the test's `0.2s` limit. Ruff is not installed in
  the local environment.

## Courses integration, offline Office previews and mobile reader (2026-11-21)

- Preserved the existing course work in an isolated topic checkout, then merged
  remote course and develop history. Grade loading retains both adaptive navigation
  and develop's theme refresh after attachment.
- Replaced extracted Office text as the primary WebView path with pinned offline
  DOCX pages and PPTX SVG slides. Bundled licenses/notices, locked build and asset
  hashes; validated package expansion before rendering and local tokenized URLs.
- Added optional local Windows Office PDF export off the UI thread. Documents
  stay on device, macro execution is disabled, original save/open actions remain
  original bytes, active Office sessions are left untouched and link options are
  restored. Static layout limits and rendering boundaries are recorded in ADR0005.
- The reader now mounts a host's actual Flet control and owns host bounds,
  suspension, theme and disposal. Missing session clients retain an in-app recovery
  pane; only an explicit external icon opens the browser.
- Phone PDF search collapses, bookmarks use a modal sheet, page images pinch zoom,
  wide fallback tables scroll and pagination wraps. Corrected E2E palette cleanup
  to restore its incoming palette instead of changing unrelated tests' defaults.
- Verification: 187 focused course/UI cases passed; full course integration suite
  subsequently passed **2072 tests, 25 skipped**. Actual local Office exported
  synthetic DOCX/PPTX to two-page PDFs. Local Chrome at 390px displayed original
  packages with slide geometry/navigation/notes and no JavaScript errors. Windows
  host rendered the DOCX in its exact-title fixture window. Startup binding now
  waits for that window instead of selecting an unrelated Flutter window, handles
  64-bit process snapshots, and has positive/ambiguity regressions. Further native
  interactions are blocked by an unrelated Windows privacy-permission dialog;
  wide/mobile browser fixture and native/device acceptance remain distinct.

- Follow-up review found the Windows host continued navigation after its cookie
  provider failed or disposal occurred during authentication. It now retains the
  successful cookie/navigation path, reports refresh failure before navigation,
  and stops disposed work. Each pane uses a separate InPrivate profile so a prior
  account's shared browser storage cannot supply authentication.
- Initial Linux CI exposed an undeclared test dependency: mobile host contracts
  import the real `flet_webview` wrapper. CI installs the pinned wrapper alongside
  pytest; runtime platform dependency choices are unchanged. Focused host/session
  regression suite: **27 passed**, Ruff clean; full/CI checks are rerun on the
  follow-up commit.

- Course quiz start now has a dedicated app-entry callback, separate from history/
  review WebViews, for integration with the native quiz branch. Its primary action
  is unavailable at a known exhausted limit, while in-progress/overdue attempts,
  fresh attempts and unlimited quizzes remain available. Module and quiz instance
  identifiers remain distinct. Native entry remains authoritative when metadata
  changes. Windows popup navigation also reuses the outer HTTP(S) URL guard.
  Baseline verification failed eight new cases; the bounded repair passes all
  thirteen callback/session/popup cases. Native callback wiring is validated in
  the cross-branch integration checkout.

- Linux CI exposed another fixture race: the assignment scenario expected a
  background fetch to finish before its initiating callback returned, and its
  short-lived asyncio loop could cancel the scheduled job. The fake now queues
  and explicitly drains fetch/retry jobs, preserving the real persistent-loop
  contract. CI reports the whole suite instead of stopping at its first failure.
- The full Linux CI run then identified two Windows fixture boundary errors: a
  fake dock imported real Win32 modules, and a Windows-routing check left the
  runner's platform as Linux. The fixtures now model those boundaries explicitly;
  all eleven focused packaging/host cases pass. No production runtime was made
  unavailable to satisfy these checks.

- Review against the real course activity service found that attempt states are
  localized before reaching the course quiz view. The prior English-only check
  could disable a resumable attempt at its limit. The view now recognizes both
  raw and localized states and treats only known terminal states as proof of
  exhaustion; unknown states proceed to the authoritative entry check. Three
  positive regressions failed on the previous commit; all ten cases now pass,
  including a service-to-view check preserving module/quiz identifiers.

## Preserve class reminders after a transient timetable failure (2026-11-21)

- A failed request for tomorrow's timetable was logged, then reconciliation
  replaced the entire persisted alarm set with today's partial results. Return
  without applying a replacement when the Portal request fails; authentication
  failures still clear reminders for the previous account, and a successful
  empty timetable still clears the schedule.
- Added Windows and Android-bridge regression cases for transient failure and
  strengthened the Android positive case to include both today and tomorrow.
- Validation on Python 3.14.3: full suite `2150 passed, 25 skipped`; focused
  notifier/schedule/store suite `192 passed`; Ruff 0.17.6 passed. Android
  packaged-artifact and device validation remain pending local SDK licensing
  and device/emulator availability.

## Store M1 security, privacy, and autostart UI hardening (2026-11-21)

- **Android Fail-Closed Secrets & `AndroidKeyStore` Hydration (`src/config.py`, `src/platform_utils/background_sync.py`, `src/gui/app_controller.py`, `src/gui/components/settings_view.py`, `src/gui/components/login_dialog.py`)**:
  - Added `_is_real_android()` (excluding iOS), `SecretStoreBackend` protocol, `register_secret_backend()`, `hydrate_secrets()`, and `pop_pending_plaintext_migration()` in `src/config.py` with zero `gui`/`flet` imports.
  - Updated `load_settings()` and `save_settings()` so real Android never writes `_SECRET_FIELDS` in plaintext to `settings.json` (failing closed when no secure backend is registered and secrets are non-empty, while stashing legacy `settings.json` secrets in RAM only until `AppSecretVault` confirms write and scrubs `settings.json`). Preserved desktop/test `keyring` fallback.
  - Added `read_app_secrets`, `write_app_secrets`, `clear_app_secrets` on `AndroidBackgroundBridge` plus `AndroidSecretBackend` (thread-safe `run_coroutine_threadsafe`, failing closed on the event loop thread), wired `AppController._startup_android_sequence()`, and offloaded async `save_settings` / `_persist_snapshot_to_settings` calls with `asyncio.to_thread`.
- **Notifier Log Sanitization (`src/notifiers/telegram.py`, `src/notifiers/discord.py`)**:
  - Replaced raw `str(e)` error logging with `HTTP <status_code>` for `httpx.HTTPStatusError` and `type(e).__name__` for `httpx.RequestError` / `Exception` (no `exc_info=True`), preventing Telegram bot tokens and Discord webhook URLs from leaking into logs; enforced `https://` + non-empty netloc for `DISCORD_WEBHOOK_URL`.
- **`PortalClient` HTTPS & Redirect Pinning (`src/core/portal_client.py`)**:
  - Enforced `https://` `base_url` without userinfo/query/fragment in `__init__`, added `_SamePortalOriginRedirectHandler` for the default `urllib` opener, verified final `response.geturl()` origin, and capped response payload size at 8 MiB.
- **Windows Elevated Handoff Hardening (`src/platform_utils/windows_update.py`)**:
  - Removed the `tempfile.gettempdir()` fallback when `LOCALAPPDATA` is unset/blank/relative, added symlink and `FILE_ATTRIBUTE_REPARSE_POINT` guards on `LOCALAPPDATA`/`UTHelper`/`update_handoff`/`handoff-*`/files, created `update_handoff` and `handoff-*` with `SE_DACL_PROTECTED` (`CurrentUser`, `Administrators`, `SYSTEM` only) via `pywin32` on `os.name == "nt"` (`0o700` on POSIX CI), wrote handoff files via `os.O_WRONLY | os.O_CREAT | os.O_EXCL`, and switched elevated `safe_cwd` to `%SystemRoot%\System32`.
- **`SettingsView` Autostart Status Visibility (`src/gui/components/settings/system_section.py`, `src/gui/components/settings_view.py`)**:
  - Moved `view._autostart_status` out of `view._sw_start_minimized_container` directly below `view._sw_start_with_windows` and managed `visible` explicitly so `DISABLED_BY_USER`, `DISABLED_BY_POLICY`, and `ERROR` states remain visible when `START_WITH_WINDOWS` is `False`.
- **Documentation (`docs/PRIVACY.md`)**:
  - Updated Android storage and credential clearing sections to document `CredentialVault` + `AppSecretVault` (`AndroidKeyStore` AES-GCM in `context.noBackupFilesDir`) and automatic scrubbing of legacy `settings.json` secrets.
- **Validation**: targeted suite (`test_config*`, `test_background_sync_bridge`, `test_portal_client`, `test_notifiers`, `test_update_packages`, `test_windows_autostart`, `test_gui_app_controller`, `test_settings_view_state`, `test_diagnostic_logging`, `test_architecture_boundaries`, `test_settings_grid_navigation`, `test_settings_autostart_ui`, `test_msstore_packaging`, `test_chplay_packaging`) passed (`373 passed`); `ruff check src tests` passed.

## Store M1 integration build and release verification (2026-11-21)

- **E2E `variants/apk_lts/` Path Alignment (`tests/e2e_store_distribution/test_tier1_auto_update_lts.py`, `test_tier4_real_world_scenarios.py`)**:
  - Updated the 3 test assertions inspecting `ApkUpdateInstaller.kt` and `ApkUpdateInstallerFlowTest.kt` to point at `extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/android/variants/apk_lts/...`.
- **Real CH Play `.aab` Build & Verifier Fixes (`scripts/prepare_android_flutter_project.py`, `scripts/build_android.ps1`, `scripts/verify_android_release.py`, `tests/test_chplay_packaging.py`)**:
  - Added `androidx.work.impl.foreground.SystemForegroundService` `tools:node="remove"` alongside `com.dexterous.flutterlocalnotifications.ForegroundService` in `prepare_android_flutter_project.py` (observed in real `UTHelper.aab` merged manifest from `work-runtime-ktx`).
  - Saved/cleared `PYTHONHOME` and `UV_INTERNAL__PYTHONHOME` inside `scripts/build_android.ps1` so `uv`-managed virtualenvs do not leak Python 3.13 `PYTHONHOME` into `serious_python`'s bundled Python 3.14.6 subprocess.
  - Updated `_read_embedded_distribution_channel` in `scripts/verify_android_release.py` to also inspect `assets/app.zip` / `*/assets/app.zip` (`base/assets/app.zip` in real `.aab` builds), with regression coverage in `tests/test_chplay_packaging.py`.
  - Built real universal CH Play `UTHelper.aab` (110.7 MB, SHA-256 `99451fa3bac89625fc5c65b68f8bcf3169b2c007e719968883b49ad11f6a03be`) and verified with `verify_android_release.py --allow-unsigned` (`12/12` checks passed: `0` updater classes in `base/dex/classes*.dex`, no `ForegroundService`, `extractNativeLibs="false"`, `BundleConfig.pb` 16 KB `uncompress_native_libraries`).
- **Local MS Store `.msix` Packaging Check**:
  - Built Windows app bundle via `flet build windows` + `prepare_windows_bundle.py` + `verify_windows_bundle.py`, packaged `UTHelper-2.5.1-msstore-test.msix` (65,093,259 bytes, SHA-256 `862a9e787aea4e200eb4dcc70e9051ca1ff6540baf04cdb8827c0ec1e13ff664`) via `scripts/package_msix.ps1 -SignMode test`, and passed `scripts/verify_msix_release.ps1` (`10/10` non-WACK checks: `makeappx_unpack`, `appx_manifest_schema`, `identity_and_version`, `manifest_resources`, `capabilities_full_trust`, `appdata_virtualization_enabled`, `startup_task_argument_free`, `pe_executables`, `visual_asset_dimensions`, `distribution_channel_msstore`; `appcert.exe` WACK requires admin and runs in Windows CI).
- **Final Combined Validation**:
  - `pytest tests extensions/flet_uth_background_sync/tests -q --tb=short` (with `PYTHONPATH=src;extensions/flet_uth_background_sync/src;.`): **2188 passed, 25 skipped** (6 upstream `sentry_sdk` deprecation warnings).
  - `ruff check src tests scripts extensions/flet_uth_background_sync/tests extensions/flet_uth_background_sync/src`: **All checks passed!**.
  - Cleaned all temporary `build/` and `E:\tmp_uth_build\` verification artifacts.

## Quiz WebView review follow-up (2026-11-21)

- Publish the quiz recovery controls when mounting fails, and close a prepared
  Moodle entry on a worker thread during reauthentication so the UI loop stays
  responsive. Recheck visibility and generation before mounting the retry.
- Allow HTTPS subframes, including cross-origin media, and `about:blank`; reject
  HTTP and non-network schemes inside frames without changing the main-frame
  same-origin rule.
- Add the quiz Python extension suite to release-source validation.
- Verification: `tests/test_quiz_player_ui.py` and
  `tests/test_release_hardening.py` passed (79 tests); scoped Ruff check passed;
  Flutter analysis was clean and Flutter tests passed (18 tests). No live quiz
  attempt or native WebView UI was used.

## Quiz M2 integration, WebView isolation & source bootstrap hardening (2026-11-21)

- **Post-M1 `origin/develop` Merge (`dc21a53`)**:
  - Merged `origin/develop` (`9788310`) into `codex/84-embedded-quiz` with `--no-ff`, retaining M1 Store/CH Play/MSIX/AndroidKeyStore hardening alongside M2 `flet_uth_quiz` and adding `'extensions/flet_uth_quiz/**'` to `.github/workflows/build-android.yml` and `.github/workflows/build-msstore.yml` PR `paths:` (plus `'pyproject.toml'` in `build-msstore.yml`).
- **Native WebView Security & Isolation (`extensions/flet_uth_quiz/`)**:
  - Configured `regexToCancelSubFramesLoading` (`quizSubframeCancelRegex`) and `isInspectable: false` in `createQuizWebViewSettings()` (`quiz_webview_settings.dart`), verified against Android's `java.util.regex.Pattern.compile`.
  - Fixed Windows/iOS `onCreateWindow -> false` main-frame leak (`quiz_player_control.dart`, `quiz_popup_policy.dart`) by adopting blocked (`invalid`/`limitReached`/`external`) popups into an offstage auto-disposing `InAppWebView` sink on Windows/iOS (`shouldAdoptBlockedPopupToCancel`), paired with `onLoadStart` main-frame origin enforcement (`_enforceLoadOrigin`).
  - Aligned `parseQuizBaseUri`, `classifyQuizPopupRequest`, `allowsQuizSubframeNavigation`, and `UthQuizPlayer.__post_init__` with `TrustedMoodleUri` (rejecting backslashes, control chars, `userInfo`, explicit `:port` including `:443`, and non-`https` when `require_session=True`).
  - Added backoff retry (`100ms`/`250ms`/`500ms`) + unique-suffix fallback + stale-profile sweep (`quiz_profile_storage.dart`), plus `UthQuizSessionCleaner` Flet service (`quiz_session_cleaner.dart`, `extension.dart`, `quiz_player_view.py`, `app_controller.py`) to purge Windows WebView2 profiles and mobile cookies/WebStorage on logout or credential change.
- **Source Bootstrap, UX Polish & Bundle Verification**:
  - Hardened `src/platform_utils/quiz_client_bootstrap.py` and `src/main.py`: cleared `uv`-injected `PYTHONHOME`/`UV_INTERNAL__PYTHONHOME` inside the child process before importing `flet_cli`, set `PYTHONUTF8=1`, `PYTHONNOUSERSITE=1`, `PIP_DEFAULT_TIMEOUT=20`, `PIP_RETRIES=3`, popped `PYTHONPATH`, added 600s `timeout`, `UTHELPER_SKIP_QUIZ_CLIENT_BUILD` opt-out, 1.5 GB disk guard, `sys.path` rollback on failure, and `FLET_DISPLAY_URL_PREFIX` cwd guard.
  - Updated `DetailView._on_quiz_entry_unavailable` (`detail_view.py`) to swap `_quiz_open_btn` back to `_open_btn` on `requires_safe_exam_browser` and `quiz_closed`, and added `"mật khẩu không chính xác"` / `"invalid password"` to `src/core/quiz_entry.py`.
  - Updated `scripts/verify_windows_bundle.py` (and `tests/test_windows_bundle_verifier.py`) to require `flutter_inappwebview_windows_plugin.dll`, `WebView2Loader.dll`, and `site-packages/flet_uth_quiz`.
- **Verification**:
  - `pytest tests/ extensions/flet_uth_quiz/tests/ extensions/flet_uth_background_sync/tests/ -q --tb=short`: **2340 passed, 25 skipped** (6 upstream `sentry_sdk` deprecation warnings).
  - `ruff check src tests scripts extensions/flet_uth_quiz extensions/flet_uth_background_sync`: **All checks passed!**.
  - `flutter analyze --no-pub && flutter test --no-pub` (`extensions/flet_uth_quiz/flutter/flet_uth_quiz`): **No issues found!**, **23/23 tests passed!**.
  - Built real Windows client via `quiz_client_bootstrap.ensure_windows_quiz_client(Path('.'))`, prepared & verified `build/windows` via `prepare_windows_bundle.py` + `verify_windows_bundle.py` (**passed**). Live quiz `784921` was left untouched (1 attempt remaining).

## Responsive class schedule review (2026-11-21)

- Replaced the fixed-width, horizontally scrolling timetable with a one-day
  agenda below 920 px and seven day columns on wider screens. The agenda and
  week view retain date selection across reflow and use day or week navigation
  according to the current width.
- Schedule summaries show the session time, subject, class code, and room. The
  existing detail view continues to carry lecturer, campus, notes, outline, and
  Portal/Zoom links. Portal fetch, cache, account namespace, refresh, and
  notification paths were left intact.
- Headless Chrome against the Flet WebRenderer at 390×844 and 1120×850 showed
  no horizontal page overflow. Synthetic fixture captures covered long course
  and room names, next-day keyboard navigation, empty day/week, loading, and
  light/dark themes. The detail dialog closed on Escape and restored focus to
  its invoking action. Chromium exposed the dialog as `alertdialog` with an
  empty accessible name even though its title is present in the semantics text;
  that Flet web semantics limitation remains. Native/device visual acceptance
  was not recorded because a Windows system permission dialog occluded native
  captures.
- Focused source regressions: **74 passed**. The first full-suite run reported
  1,697 passed, 25 skipped, and one settings-test fixture failure; the fixture
  now models both Portal clients and the schedule cache, and its focused test
  passes. The full suite was not rerun after that fixture repair. Ruff is not
  installed in the local environment.

## M3 Part A: PR #99 hardening, in-app WebView default, and schedule/courses/radar UX & accessibility (2026-11-21)

- **Gitflow Merge & Repo Hygiene**:
  - Merged `origin/develop` (`1af2fef`, post-M1 + M2) into `feature/Lich-hoc` with `--no-ff` (`0470b52`), preserving all M1 Store/Security (`SecretStoreBackend`, `AndroidKeyStore`, `distribution.py`, `android_updates.py`, `PortalClient` origin/8 MiB hardening, `_startup_android_sequence`, transient-failure reminder guard) and M2 Quiz (`QuizSessionLease`, `QuizPlayerView`, `quiz_client_bootstrap`, `FLET_FORCE_WEB_SERVER`, `extensions/flet_uth_quiz`) work, keeping both `'courses_view'` and `'quiz_player_view'` in `AppController._rebuild_colors` and retaining all prior log entries.
  - Removed 4 stray tracked files at repository root (`cd`, `git`, `py`, `COMMAND_BUILD.md`).
  - Fixed `packaging/windows/Package.wxs:42` (`DesktopShortcut` `<RegistryValue Root="HKCU" ...>`) so per-user MSIX/WiX shortcut registration matches `InstallScope="perUser"` without requiring HKLM elevation.
- **Security, Token Isolation, Session/Cache & PR #99 Fixes**:
  - Added `src/core/url_validation.py` (`validate_https_url`, `is_trusted_uth_lms_url`) enforcing strict `https://`, clean host, no embedded credentials, no control characters, and trusted UTH origins for LMS links.
  - Refactored `PortalClient.fetch_week` and `fetch_credit_progress` (`src/core/portal_client.py`) to use `_current_generation()`, `_cached_token(username)`, `_login(...)`, and `_store_token(...)` with M1's `_SamePortalOriginRedirectHandler` and `_MAX_PORTAL_RESPONSE_BYTES`.
  - Wrapped `MoodleClient.fetch_grade_report_html` (`src/core/client.py`) in `with self._session_lock:`, added `_session_owner` / `clear_session()` / `_reset_session_if_account_changed()`, and exposed `fetch_grade_report_html` / `last_grade_report_error` on `MoodleService` (`src/core/moodle_service.py`, `src/core/data_orchestrator.py`, `src/core/course_grades_service.py`) so `CourseGradesService` never reaches into `orchestrator.client`.
  - Namespaced `CourseGradeMonitor` (`course_grades_snapshot_<digest>.json`, single grade-change alert vs duplicate `%` alert) and `AcademicGradeService` (`portal_grades_cache_<digest>.json`, `portal_progress_cache_<digest>.json`, `SafeFileIO`, username redacted from `logger.info`), fixed `"heSo"` proportional factor conversion in `normalizer.py`, and deduplicated retaken courses by highest `credit_grade` in `gpa_planner.py`.
  - Guarded `_portal_week_client`, `_week_schedule_cache`, and `calendar_view.reset_schedule` with `getattr(...)` across `_complete_login_success` and `_on_settings_saved` in `src/gui/app_controller.py`; eliminated redundant N+1 HTML grade scraping in `_check_grades_background`; fixed `ScheduleWeekView._prefetch_async` generation checks inside loop and post-sleep and cleared `_weeks`/`_live_at` on `ScheduleAuthenticationError`.
- **In-App WebView Default & Explicit External Opt-Out**:
  - Added `src/gui/components/in_app_webview.py` (`InAppWebViewDialog` + `supports_native_webview`) and `flet-webview==0.86.5` in `pyproject.toml` (`[tool.flet.android.dependencies]` / `ios.dependencies`). Native `flet_webview.WebView` opens on Android/iOS/macOS; Windows/Web uses a bounded HTTPS preview reader with an explicit `"Mở bằng trình duyệt ngoài"` opt-out button (never silently launching the external browser).
  - Routed `ScheduleWeekView`, `CalendarView`, `DetailView` (`"Mở trong ứng dụng"`, Markdown links, and post-submission links), and `AppController` links through `on_open_url` by default with explicit `Icons.OPEN_IN_NEW_ROUNDED` external opt-out buttons (`44x44`, `ft.Semantics`), keeping `UthQuizPlayer` same-origin quiz pinning intact.
- **Responsive Layout, Theme Propagation & Accessibility**:
  - Updated `ScheduleWeekView` (`update_theme`, `_initial_layout_width` subtracting `_RAIL_WIDTH`, responsive clamped `_show_outline` & `_show_session_details` modals with `modal=True`, `semantics_label`, `Escape`, focus restore, `height=44` retry), `CalendarView` (skip `_render_week()` in `"schedule"` mode, `height=44` mode pills, `expand=True` week strip cells), `CoursesView` & `ViewManager` (`update_theme()`, compact 3-tile summary bar via `expand=True` + tightened padding/2-line labels, `set_stale_notice()`), `GradeOverviewView` & `academic_radar/*` (`<404px` dynamic radar chart scaling, clamped scrollable modals/sheets, explicit error retry, info dialog), `DesktopWindowHeader`, `TodaySchedulePanel`, `DetailView`, and `AppController` (`_sync_rail_active()` on Calendar/Grades close, mobile `44x44` header targets).
  - **Flet Web Semantics Note**: Verified in Chromium (`Flet 0.86.5` WebRenderer) that `AlertDialog(..., semantics_label=...)` maps the inner dialog surface to `SemanticsRole.alertDialog` (`dhB`) alongside an outer `namesRoute` semantics node carrying the label; pairing `semantics_label` on both `AlertDialog` and its `title` ensures assistive tech announces the dialog title cleanly.
- **Verification**:
  - `ruff check src tests scripts extensions/flet_uth_quiz extensions/flet_uth_background_sync`: **All checks passed!**.
  - `pytest tests extensions/flet_uth_quiz/tests extensions/flet_uth_background_sync/tests -q --tb=short`: **2423 passed, 26 skipped** (0 failed).
  - Playwright + Flet ASGI Web verification (`360x800`, `390x844`, `1120x850`, dark `midnight_blue` & light `steel_light`): **PASS** (`0` console/page errors, `0` horizontal overflow across Schedule, Session Details, Outline, Calendar, Courses, Grades, Detail, and `InAppWebViewDialog`; `Escape` dismisses modals and `InAppWebViewDialog` opens in-app without leaving the page; `trình duyệt ngoài` icon buttons exposed in Chromium AXTree).

## M3 Part A Iteration 2b: Verifier & Challenger Remediation (2026-11-21)

- **ScheduleWeekView Prefetch & Resize Shrink (`src/gui/components/schedule_week_view.py`)**:
  - Tracked `_prefetch_task` and `_prefetch_generation` so `reset()` cancels any running prefetch task, clears `_prefetching` / `_prefetch_generation`, and restarts the 9-week `±4` background prefetch immediately when `visible=True`, while `finally:` only clears state when `_prefetch_generation in (None, generation)`.
  - Updated `_on_size_change()` to re-render on any shrink in wide mode (`width < previous_width` and `width >= 920`) or width delta `>= 8px`.
- **PortalClient Streaming Gzip Bomb Protection (`src/core/portal_client.py`)**:
  - Replaced single-shot `gzip.decompress(raw)` with `_decompress_gzip_bounded()` using `zlib.decompressobj(16 + zlib.MAX_WBITS)` in bounded chunks (`step = 64 KiB`, output slice `min(256 KiB, remaining)`), aborting immediately at `_MAX_PORTAL_RESPONSE_BYTES` (`8 MiB`) and matching `Content-Encoding` case-insensitively (`"gzip" in ...lower()`).
- **In-App WebView SSRF & Markdown URI Sanitization (`src/core/url_validation.py`, `src/gui/components/in_app_webview.py`, `src/gui/core/utils.py`)**:
  - Added `validate_public_https_url()` in `src/core/url_validation.py` rejecting `localhost`, `.localhost`, `.local`, literal unsafe IPs, and DNS-resolved loopback/private/link-local/multicast/unspecified/reserved/non-global IPs (`ipaddress.ip_address` + `socket.getaddrinfo`, including IPv4-mapped IPv6). Wired into `InAppWebViewDialog`, `_fetch_https_preview`, and `_HttpsOnlyRedirectHandler`.
  - Added case-insensitive `on_page_started` and `on_url_change` scheme/host validation on native `flet_webview.WebView` that closes the dialog if an untrusted URL appears.
  - Sanitized `<a href=...>` and `<img src=...>` in `html_to_markdown()` so only clean `http://`/`https://` URLs (plus internal `cache/images/<sha256>.<ext>` assets for cached Moodle images) are emitted as Markdown links/images, stripping `javascript:`, `data:`, `vbscript:`, and `file:` URIs to plain text.
- **DetailView Copy, Academic Radar Modal Escape & Code Hygiene**:
  - Aligned `DetailView.update_detail()` CTA text (`"Mở trong ứng dụng"`) and non-SEB/non-THNN notice strings with the in-app WebView default while keeping `_header_open_btn` labeled `"Mở bằng trình duyệt ngoài"`.
  - Added `Escape` `KeyboardListener` and `page.pop_dialog()` dismissal (with overlay fallback) to `GradeOverviewView._show_planner_dialog`, `ExpectedGradeDialog`, `GpaDetailSheet`, `show_course_components_dialog`, and `MetricDetailSheet`.
  - Removed the dead 2-mode branch in `CalendarView.update_theme` and duplicate `grades_btn` update in `ViewManager.show_grades`.
  - Added `subject_code` (`maHocPhan`) to `CourseGradeItem` / `SemesterNormalizer` so `cumulative_gpa4` and `calculate_overall_gpa` deduplicate retaken courses across different `maLopHocPhan` sections.
- **Verification**:
  - Added regression tests across `tests/test_schedule_week_view.py`, `tests/test_portal_client.py`, `tests/test_url_validation.py`, `tests/test_in_app_webview.py`, `tests/test_detail_theme.py`, `tests/test_grade_overview_view.py`, `tests/test_academic_radar_service.py`, and updated `tests/test_submission_race_condition.py`.
  - `ruff check src tests scripts extensions/flet_uth_quiz extensions/flet_uth_background_sync`: **All checks passed!**.
  - `pytest tests extensions/flet_uth_quiz/tests extensions/flet_uth_background_sync/tests -q --tb=short`: **2444 passed, 26 skipped** (0 failed).
  - Playwright + Flet Web ASGI verification (`360x800`, `390x844`, `1120x850`, dark & light across `DetailView`, `ScheduleWeekView`, `CoursesView`, `GradeOverviewView`): **PASS** (`0` overflow, `0` console/page errors, `DetailView` AXTree exposes `"Mở trong ứng dụng"` without `"Mở trong trình duyệt"` and opens `InAppWebViewDialog` in-app).

## M3 Part A Iteration 3b: Challenger & Secondary Reviewer Remediation (2026-11-21)

- **PortalClient Multi-Member & Truncated Gzip Hardening (`src/core/portal_client.py`)**:
  - Rewrote `_decompress_gzip_bounded()` with a zero-copy `cursor` loop checking `if decomp.eof:` **before** `decomp.unconsumed_tail` so multi-member streams exceeding `256 KiB` advance cleanly to the next member instead of looping infinitely or growing `decomp.unused_data` unboundedly, added a zero-progress guard plus strict `cursor > member_start` check, avoided calling `decomp.flush()` after `decomp.eof`, and verified `decomp.eof` after stream completion so truncated gzip streams (e.g., missing 8-byte CRC32/ISIZE trailer) raise `PortalProtocolError`.
- **Alternative IPv4 Literal SSRF Blocking (`src/core/url_validation.py`)**:
  - Added `_parse_literal_ip()` and pure-Python POSIX `inet_aton` fallback `_parse_posix_inet_aton()` before `resolve_dns` in `validate_public_https_url()` so decimal, octal, hex, and short 1/2/3/4-part IPv4 literals (e.g., `2130706433`, `0177.0.0.1`, `0x7f000001`, `0x7f.0.0.1`, `127.1`, `0`, `2852039166`, and trailing-dot forms) resolve to canonical dotted-quads immediately (`< 1ms`) without calling `socket.getaddrinfo`, blocking them in both `validate_public_https_url(..., resolve_dns=False)` and `InAppWebViewDialog`.
- **UI/UX & Markdown Defense-in-Depth Polish (`src/gui/components/academic_radar/radar_card.py`, `src/gui/components/detail_view.py`, `src/gui/core/utils.py`)**:
  - Wrapped `AcademicRadarCard._show_radar_info` dialog content in `ft.KeyboardListener(autofocus=True)` for `Escape` dismissal via `page.pop_dialog()` (with overlay fallback), matching all other `academic_radar` and `GradeOverviewView` modals.
  - Aligned `DetailView` THNN fallback notice copy with the in-app CTA and top-right external browser button.
  - Escaped `[` and `]` inside Markdown link labels in `html_to_markdown._link_repl`.
- **Verification**:
  - Added regression tests in `tests/test_portal_client.py`, `tests/test_url_validation.py`, `tests/test_in_app_webview.py`, `tests/test_grade_overview_view.py`, and `tests/test_detail_theme.py`.
  - `ruff check src tests scripts extensions/flet_uth_quiz extensions/flet_uth_background_sync`: **All checks passed!**.
  - `pytest tests/test_architecture_boundaries.py tests/test_repository_governance.py -q --tb=short`: **11 passed**.
  - `pytest tests extensions/flet_uth_quiz/tests extensions/flet_uth_background_sync/tests -q --tb=short`: **2458 passed, 26 skipped** (0 failed).

## M3 Part B Iteration 1b: Merge `origin/develop`, Cross-Feature Integration, Security & UX Remediation (2026-11-22)

- **Merge & Packaging / CI Parity (`pyproject.toml`, `.github/workflows/`, `scripts/verify_*`)**:
  - Merged `origin/develop` (`08efdbed`) into `codex/courses-mobile-review` via `--no-ff` merge commit, preserving M1 (`DistributionProfile`, AndroidKeyStore secret vault, CH Play stripping & 16 KB alignment), M2 (`QuizPlayerView`, `flet_uth_quiz`, `quiz_client_bootstrap.py`), and M3A (`ScheduleWeekView`, `InAppWebViewDialog`, `url_validation.py`, `PortalClient` generation-guarded tokens & bounded gzip, `CourseGradeMonitor`, `GradeOverviewView`, `DesktopWindowHeader` semantics, `calendar_view.py` 44×44dp/semantics) alongside M3B (`AdaptiveNavShell`, `CoursesCoordinator`, offline `office_viewer/`, `WindowsOfficeBridge`, `EmbeddedWebViewHost`).
  - Restored `network_security_config.xml` at `extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/android/src/main/res/xml/network_security_config.xml` and removed the misplaced directory-rename path.
  - Kept `version = "2.5.1"`, `httpx>=0.28.1`, `flet-uth-quiz==0.1.0`, `target_sdk_version = 36`, Android `allowBackup="false"`, `usesCleartextTraffic="false"`, `networkSecurityConfig="@xml/network_security_config"`, and deduplicated `pillow>=13.0.0` to core dependencies.
  - Added `'src/assets/office_viewer/**'` triggers to `build-android.yml` & `build-msstore.yml` and extended `scripts/verify_windows_bundle.py`, `scripts/verify_msix_release.ps1`, and `scripts/verify_android_release.py` to assert the 9 core `office_viewer/` static assets.
- **Core Client & Portal Parity (`src/core/portal_client.py`, `src/core/client.py`)**:
  - Updated `PortalClient.fetch_current_semester_courses()` to use `_current_generation()`, `_cached_token(username)`, `_store_token(..., generation)`, and 401 retry parity with `fetch_day`/`fetch_week`.
  - Retained `urllib` in `src/core/client.py` and guarded M3B session helpers (`get_sesskey`, `get_session_cookies`, `submit_session_form`, `open_session_raw`, `open_session_url`, `download_session_file`) under `self._session_lock` and `self._reset_session_if_account_changed()`, plus bounded `max_bytes` in `download_file()`.
- **Cross-Feature Integration Wiring (`src/gui/app_controller.py`, `src/gui/view_manager.py`, `src/gui/components/grade_overview_view.py`, `src/gui/controllers/courses_coordinator.py`)**:
  - Wired `Courses <-> Quiz` (`on_start_quiz=self._start_course_quiz`, `_on_quiz_player_closed`, `_on_course_quiz_entry_unavailable`, mobile `nav_shell.set_immersive(True)` handling unmounted `bar.page` safely, `QuizPlayerView.request_close` on nav switch & exit, and account-switch cleanup across `quiz_player_view`, `course_grade_monitor`, and `courses_coord`).
  - Wired `GradeOverviewView` `"Môn học"` (`on_open_courses`) -> `course_grades_view` (`CoursesView`) via `ViewManager` without altering the `"grades"` rail state, and fixed `_header_compact_padding` initialization in `_build_header_container()` for mobile layout startup.
- **Security & UX Hardening (`local_preview_server.py`, `embedded_webview_host.py`, `webview_pane.py`, `courses_state.py`, `windows_office_bridge.py`, `office_viewer_service.py`, `pptx_host.js`, `document_reader_view.py`, `course_detail_pane.py`)**:
  - Isolated `/session/` onto its own loopback HTTP server port separate from `/viewer/`, added `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`, `Cross-Origin-Resource-Policy: same-origin`, and `_SESSION_HTML_CSP` on `_serve_session()` and 302 redirects, escaped `<base href>`, and replaced `startswith` with `_is_same_moodle_origin_url()`.
  - Enforced `url_validation`-aligned HTTPS / active-loopback URL validation (`safe_http_url`, `_validate_webview_url`), `flet_webview` `prevent_links` + start/change URL checks, `WindowsWebView2Dock` `navigation_starting` scheme cancellation, `/viewer/` popup lockout, `are_dev_tools_enabled = False`, `are_host_objects_allowed = False`, `_lock`-protected `_pending_scripts`/disposal, mid-init `ctrl.close()`, stale `uth*` profile cleanup, HTTPS `is_secure = True` cookie promotion, `SetWindowLongPtrW.argtypes`/`restype`, and `CoursesWebViewPane` Flet-thread marshaling + removal of the redundant `80.0` bottom inset.
  - Added `WaitForSingleObject(handle, 3000)`, `TemporaryDirectory(..., ignore_cleanup_errors=True)`, and System32 PowerShell preference in `windows_office_bridge.py`; rejected ZIP symlinks/special files and forged central-directory XML expansion in `office_viewer_service.py`; stripped `animate`/`set` and `data:image/svg+xml` hrefs in `pptx_host.js` while retaining `<foreignObject>` slide text rendering.
  - Wired `on_error` Tier B native fallback in `DocumentReaderView._build_webview`, skipped redundant `PdfDocumentSession.render_page_png(0)` when `pdf_in_webview=True`, hid `_night_btn` for WebView2 PDFs, added `DocumentReaderView.handle_key_event` (`Esc`/page/search), switched `CourseDetailPane` Moodle WebView triggers to `LANGUAGE_ROUNDED`, and wrapped `_segment_pills` content in `ft.Semantics`.
- **Verification**:
  - Added regression tests across `tests/test_courses_app_integration.py`, `tests/test_courses_reader_and_preview_server.py`, `tests/test_embedded_webview_session_isolation.py`, `tests/test_office_viewer_service.py`, `tests/test_chplay_packaging.py`, and `tests/test_msstore_packaging.py`, and updated `tests/test_release_hardening.py` and `tests/test_gui_app_controller.py`.
  - Verified with full `pytest`, `ruff check src tests scripts`, `tests/test_architecture_boundaries.py`, `git diff --check`, and `flutter analyze && flutter test` on `flet_uth_quiz`.

## M3 Part B Iteration 2: Security, Integration & UX Polish Remediation (2026-11-22)

- **Viewer Token Case & Missing-Account Quiz Re-Auth (`src/gui/components/courses/embedded_webview_host.py`, `src/gui/app_controller.py`)**:
  - Updated `WindowsWebView2Dock._is_navigation_uri_allowed()` to normalize only scheme and netloc while preserving exact case-sensitive `/viewer/<token>/` matching (fixing mixed-case `secrets.token_urlsafe(24)` self-navigation rejections) and blocking `..` path traversal.
  - Updated `AppController._start_course_quiz()` to pass an `async` retry callback for `state == "missing_account"` and guarded `retry_callback()` in `_show_quiz_auth_dialog()` with `inspect.isawaitable(...)`.
- **Office ZIP Bomb & WebView HTML-Fallback / Blocked-URL Hardening (`src/core/courses/office_viewer_service.py`, `src/gui/components/courses/webview_pane.py`)**:
  - Updated `is_supported_office_package()` to stream-verify all non-directory ZIP entries against `_MAX_TOTAL_UNCOMPRESSED_BYTES`, preventing forged `file_size` headers on non-XML media entries from bypassing ZIP-bomb bounds.
  - Hardened `CoursesWebViewPane`: validated `_navigate_link()` and `extracted_links` against `safe_http_url()` or active `LocalPreviewServer.is_active_loopback_origin()`, restricted `_load_authenticated_html_fallback()` loopback fetches strictly to active preview origins with `_SameOriginRedirectHandler`, and enforced `Blocked disallowed WebView URL:` errors in `_on_host_error()` by disposing the host and rendering a blocked-URL card.
- **Session Bridge, PDF Fallback & Semantics Polish (`src/core/courses/local_preview_server.py`, `src/gui/components/courses/document_reader_view.py`, `src/gui/components/courses/course_detail_pane.py`)**:
  - Stripped pre-existing `<base ...>` tags before injecting `<base href>` in `_rewrite_session_html()` and added `_SESSION_HTML_CSP` to 302 session redirects.
  - Restored `self._night_btn.visible = True` when `DocumentReaderView._build_body()` falls through synchronously from WebView PDF to `_build_native_pdf_body()`.
  - Added `exclude_semantics=True` to `CourseDetailPane._segment_semantics` pills to avoid duplicate accessible labels.
- **Verification**:
  - Added regression tests in `tests/test_embedded_webview_window_binding.py`, `tests/test_courses_app_integration.py`, `tests/test_office_viewer_service.py`, `tests/test_courses_activities_and_webview.py`, and `tests/test_courses_reader_and_preview_server.py`.

## M3 Part B Iteration 3: Packaging `compileall -b` Fix (`olefile` -> `xlrd.compdoc.CompDoc`) (2026-11-22)

- **Root Cause & Dependency Removal (`pyproject.toml`, `src/core/courses/document_converter.py`)**:
  - Removed `"olefile>=0.47"` from `[project.dependencies]` in `pyproject.toml` (its unimported Python 2 legacy module `olefile/olefile2.py` failed `python -m compileall -b` under Python 3.14 with `SyntaxError: invalid hexadecimal literal` at `0xFFFFFFFAL`, aborting `serious_python` packaging across CH Play, APK LTS, MS Store MSIX, and iOS).
  - Replaced `_olefile.OleFileIO` in `_convert_legacy_doc()` and `_convert_legacy_ppt()` with `xlrd.compdoc.CompDoc(data, logfile=io.StringIO())`, reading each stream (`"WordDocument"`, `"1Table"`/`"0Table"`, `"PowerPoint Document"`) at most once via `get_named_stream(...)`, enforcing `[:_MAX_LEGACY_STREAM_BYTES]`, handling missing/`None` streams and `(_CompDocError, OSError, ValueError, struct.error, IndexError, AssertionError, TypeError)` cleanly, and retaining `_xlrd` optional-import fallback.
- **Verification**:
  - Added regular-FAT / mini-stream (`< 4096 B`) CFB, malformed CFB, `capsys` stdout-silence, `_MAX_LEGACY_STREAM_BYTES`, and no-`olefile` regressions in `tests/test_courses_pdf_and_legacy_docs.py` plus dependency guard assertions in `tests/test_courses_m1_webview_packaging.py`.
  - Verified with full `pytest` (`2891 passed, 26 skipped`), `ruff check src tests scripts`, `tests/test_architecture_boundaries.py`, `git diff --check`, and isolated Python 3.14 `compileall -b -q` across `[project.dependencies]`.

## M3 Part B Iteration 4: `CompDoc` Bounded Cycle-Safe Reader & Malformed-CFB Hardening (2026-11-22)

- **Hardening (`src/core/courses/document_converter.py`)**:
  - Added `_open_compdoc_safe()` pre-validating `len(data) >= 512`, `_OLE2_MAGIC`, and `ssz >= 3` before constructing `_CompDoc(data, logfile=io.StringIO())`, preventing `ZeroDivisionError` in `CompDoc.__init__` when `ssz < 2` (`nent == 0`) or `ssz == 2` (`nent - 1 == 0`).
  - Replaced `ole.get_named_stream(...)` in `_convert_legacy_doc()` and `_convert_legacy_ppt()` with `_read_compdoc_stream_bounded(ole, name, _MAX_LEGACY_STREAM_BYTES)`, which validates `etype == 2`, non-negative stream/sector sizes, caps `target_bytes = min(d.tot_size, max_bytes)` before allocating, walks `SAT`/`SSAT` iteratively with a `visited` cycle set, `0 <= s < max_sid` bounds, `EOCSID` (`-2`) termination, system-sector overlap protection, and immediate exit when `remaining <= 0`.
  - Added `_precheck_ole2_xls()` in `_convert_legacy_xls()` to reject malformed `ssz < 3` headers and cyclic `SSAT` mini-stream chains before `xlrd.open_workbook(...)`, capped `_collect_ppt_binary_slides()` recursion at `_MAX_PPT_CONTAINER_DEPTH = 64`, and added `ZeroDivisionError` and `RecursionError` to `_convert_legacy_doc()` and `_convert_legacy_ppt()` exception tuples.
- **Verification**:
  - Added `test_legacy_ole2_adversarial_ssat_cycles_ssz_dir_cycles_and_bounded_reader` and `_CompDoc = None` fallback coverage in `tests/test_courses_pdf_and_legacy_docs.py` (cyclic `SSAT` on `.doc`/`.ppt`/`.xls`, `ssz` 0/1/2, cyclic `left_DID`, 1000-level PPT container, premature `EOCSID`, oversized `tot_size = 0x7FFFFFFF`, negative `tot_size`, out-of-bounds `SSAT`, cyclic `SAT`, storage `etype=1`, zero stdout).
  - Verified post-commit with full `pytest` (`2892 passed, 26 skipped`), `ruff check src tests scripts`, `tests/test_architecture_boundaries.py`, `git diff --check`, and isolated Python 3.14 `compileall -b -q` across `[project.dependencies]`.

## M3 Part B Iteration 5: `_precheck_ole2_xls` `"Book"` Bypass & `xlrd` Silent `logfile` Remediation (2026-11-22)

- **Fixes (`src/core/courses/document_converter.py`)**:
  - Removed the unconditional `break` in `_precheck_ole2_xls()` (`for qname in ("Workbook", "Book"):`) so both `"Workbook"` and `"Book"` entries are validated unconditionally whenever present, preventing an empty `"Workbook"` (`tot_size = 0`, `first_SID = -2`) from bypassing `SSAT`-cycle detection on `"Book"` when `xlrd.book.Book.biff2_8_load` falls through on falsy `b""`.
  - Passed `logfile=io.StringIO()` to `_xlrd.open_workbook(file_contents=data, on_demand=True, logfile=io.StringIO())` in `_convert_legacy_xls()` so `xlrd` / `CompDoc` diagnostic warnings never leak to `stdout`.
- **Verification**:
  - Added `test_legacy_xls_empty_workbook_with_cyclic_book_ssat_and_silent_logfile` in `tests/test_courses_pdf_and_legacy_docs.py` covering empty `"Workbook"` + 2-node cyclic `SSAT` (`0 -> 1 -> 0`) `"Book"` (`< 1.0s`, zero stdout) and trailing non-512-byte `.xls` `xlrd.open_workbook` silence (`capsys.readouterr().out == ""`).
  - Verified post-commit with `ruff check src tests scripts`, `tests/test_architecture_boundaries.py`, `tests/test_courses_pdf_and_legacy_docs.py`, full `pytest` (`tests`, `extensions/flet_uth_quiz/tests`, `extensions/flet_uth_background_sync/tests`), `git diff --check`, and clean `git status --short`.

## M4 Final Integration: Release Gate, LTS Auto-Updater & Dependabot Hardening (2026-11-22)

- **Release Inventory & Tag Pipeline Parity (`scripts/release_inventory.py`, `scripts/package_unsigned_ipa.py`, `.github/workflows/release.yml`, `.github/workflows/build-ios.yml`, `tests/test_release_inventory.py`, `tests/test_package_unsigned_ipa.py`, `tests/e2e_store_distribution/harness.py`)**:
  - Added `"office_viewer_assets"` to `_EXPECTED[".apk"][3]` in `scripts/release_inventory.py` to match `scripts/verify_android_release.py --require-office-viewer` emitted by `.github/workflows/release.yml`, preventing `InventoryError` during `publish-exact-release`.
  - Updated `tests/test_release_inventory.py` and `tests/e2e_store_distribution/harness.py` with `"office_viewer_assets"`, added end-to-end schema verification from `verify_android_release(..., require_office_viewer=True)` into `verify_release_inventory()` (plus missing-check failure coverage), and added `scripts/package_unsigned_ipa.py` to isolated `python -I` CLI bootstrap coverage.
  - Aligned `.github/workflows/release.yml`: installed `"flet[cli]==0.86.5"` explicitly in `build-signed-android` and `build-unsigned-ios`, ran `scripts/prepare_android_flutter_project.py --project-root build/flutter --channel apk_lts --target-sdk 36` after `flet-android-notifications-patch`, and added `--require-office-viewer` (`verify_ios_app_office_viewer_assets`) to `scripts/package_unsigned_ipa.py` + `release.yml` + `build-ios.yml` with tests in `tests/test_package_unsigned_ipa.py`.
- **`apk_lts` / `exe_lts` Auto-Updater Reliability Fixes (`src/core/update_coordinator.py`, `src/gui/app_controller.py`, `ApkUpdateDownloadManager.kt`, `ApkUpdateInstaller.kt`)**:
  - Fixed `UpdateCoordinator.shutdown()` race (`pr82-shutdown-detach-race`) by marking `self._detached_downloader = True` under `self._lock` before `self._stop.set()` when `_downloader.detach` is callable, with regression test in `tests/test_update_coordinator.py`.
  - Hardened `AppController._open_external_update_url()` to pin strict `https://github.com/Chouwzi/UTHelper/releases/...` URLs (default/443 port, no userinfo/query/fragment/`..`), separated `_update_manual_download` from `_update_ready` on `MANUAL_DOWNLOAD_REQUIRED` so subsequent `UPDATE_AVAILABLE` cannot overwrite `"Mở trang tải"` with `"Cài đặt"`, and cleared `_update_ready = False` on `INSTALL_FAILED` when `_update_open_release_page` is `True` or `event.message` is `source_unavailable` / `Windows installer is unavailable` / `installer_unavailable` / `sha256_mismatch` / `size_mismatch` (`tests/test_gui_app_controller.py`).
  - Synchronized `ApkUpdateDownloadManager` (`start`, `status`, `cancel`) with `lock`, handled nullable `DownloadManager.query(...)` cursors without NPE (returning `"download_manager_unavailable"` in `query()` / `null` in `findRequestId()`), and ranked `findRequestId()` candidates by status (`STATUS_RUNNING` > `STATUS_PENDING` > `STATUS_PAUSED` > `STATUS_SUCCESSFUL` > `STATUS_FAILED`).
  - Preserved valid pre-existing `stagedApk` on `CancellationException` in `ApkUpdateInstaller.verifyLocalAndOpen()` while still deleting `stagedApk` on validation/metadata failures, and added bounded stale `update-*.apk` / `.part` cleanup in `cacheDir/verified_updates` and `ExternalFilesDir` excluding active `DownloadManager` destinations (`ApkUpdateDownloadManagerTest.kt`, `ApkUpdateInstallerFlowTest.kt`).
- **Dependabot Pin Governance (`.github/dependabot.yml`)**:
  - Added explicit `ignore:` rules for intentionally pinned toolchain/ABI/plugin dependencies across `pub` (`flet`), `pip` (`flet`, `winrt-Windows.ApplicationModel`, `flet-android-notifications`, `webview2-Microsoft.Web.WebView2.Core`), and `gradle` (`androidx.room:*`, `org.jetbrains.kotlin:kotlin-gradle-plugin`, `androidx.core:core-ktx`, `androidx.work:work-runtime-ktx`) while preserving `tests/test_repository_governance.py`.
- **Verification**:
  - `pytest tests extensions/flet_uth_quiz/tests extensions/flet_uth_background_sync/tests -q --tb=short`: **2904 passed, 26 skipped** (0 failed).
  - `ruff check src tests scripts extensions/flet_uth_quiz extensions/flet_uth_background_sync`: **All checks passed!**.
  - Android Gradle (`chplay` `testDebugUnitTest bundleReleaseAar`, `classes.jar` scan: 96 classes / 0 updater leaks) and `apk_lts` unit tests (`ApkUpdateDownloadManagerTest` 5/5, `ApkUpdateInstallerTest` 9/9, `ApkUpdateInstallerFlowTest` 3/3 non-`FileProvider` tests; note the 2 pre-existing `FileProvider.getUriForFile` tests in `ApkUpdateInstallerFlowTest` hit AndroidX `core:1.17.0` `SimplePathStrategy.belongsToRoot` hardcoded `'/'` on Windows host JVM and run on Ubuntu CI).

## M4 Final Integration Iteration 2: Updater Retry Loop, Null DownloadManager Cleanup & Defense-in-Depth Remediation (2026-11-22)

- **Auto-Updater & Packaging Fixes**:
  - `src/core/update_coordinator.py`: In `_perform_confirmation()`, when `INSTALL_FAILED` reports non-retryable package integrity/metadata errors (`sha256_mismatch`, `size_mismatch`, `invalid_apk`, `package_mismatch`, `release_version_mismatch`, `installed_signer_mismatch`, `manifest_signer_mismatch`, `apk_signature_invalid`, `release_metadata_invalid`), safely unlink the invalid staged file (catching `OSError`) and clear `self._ready_path = None`; also clear `self._ready_path = None` for `source_unavailable` / `installer_unavailable` / `Windows installer is unavailable` while preserving `supports_cached_package_retry` semantics for `permission_required`, `bridge_failed`, and `file_provider_unavailable`.
  - `extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/android/variants/apk_lts/kotlin/com/uthelper/backgroundsync/update/ApkUpdateInstaller.kt`: Updated `cleanupStaleUpdateFiles()` to return early when `DownloadManager` or `manager.query(DownloadManager.Query())` returns `null`, preventing blind deletion of active `update-*.apk` files in `ExternalFilesDir`.
  - `src/gui/app_controller.py`: Hardened `_open_external_update_url()` to reject `0x7F..0x9F` DEL/C1 control characters, raw or percent-decoded backslashes (`\`), and percent-decoded `..` path segments.
  - `scripts/package_unsigned_ipa.py`: Updated `verify_ios_app_office_viewer_assets()` to reject symlink members (`stat.S_ISLNK(member.external_attr >> 16)`) and directory entries inside nested `app.zip` bundles.
- **Tests Added / Hardened**:
  - `tests/test_update_coordinator.py`: Added parameterized invalid-package retry tests, unlink-`OSError` resilience test, `Windows installer is unavailable` test, `file_provider_unavailable` cached-retry preservation test, and tightened `test_shutdown_marks_detach_before_stop_so_completed_download_is_not_deleted` to block deterministically before `_detach_downloader()` runs.
  - `tests/test_gui_app_controller.py`: Added DEL/C1/backslash/`%2e%2e` hostile URL assertions and full `AppController` + `UpdateCoordinator` `sha256_mismatch` -> `"Thử lại"` re-download integration test.
  - `tests/test_package_unsigned_ipa.py`: Added `test_inspector_rejects_symlink_in_nested_app_zip`.
  - `extensions/flet_uth_background_sync/.../ApkUpdateInstallerFlowTest.kt`: Added `preservesExternalUpdateApksWhenDownloadManagerQueryReturnsNull` (using `NullCursorShadowDownloadManager`) and `preservesExternalUpdateApksWhenDownloadManagerServiceIsNull`.
- **Verification**:
  - `pytest tests extensions/flet_uth_quiz/tests extensions/flet_uth_background_sync/tests -q --tb=short`: **2918 passed, 26 skipped** (0 failed).
  - `ruff check src tests scripts extensions/flet_uth_quiz extensions/flet_uth_background_sync`: **All checks passed!**.
  - Android Gradle: `chplay` `testDebugUnitTest bundleReleaseAar` (`BUILD SUCCESSFUL`, 0 leaked updater classes) and `apk_lts` `bundleReleaseAar` + `ApkUpdateDownloadManagerTest` (5/5) + `ApkUpdateInstallerTest` (9/9) + `ApkUpdateInstallerFlowTest` (5/5 non-`FileProvider` tests including null-cursor & null-service preservation).

## Post-M4 Hotfix & UI Polish: Windows Quiz Client NuGet Auto-Bootstrap, Settings Tab-Switch Guard & Overview Dashboard Redesign (2026-11-22)

- **Windows Source Checkout `nuget.exe` Provisioning, Cold-Build Timeout & CMake Recovery (`src/platform_utils/quiz_client_bootstrap.py`, `tests/test_quiz_packaging.py`)**:
  - Fixed `NUGET-NOTFOUND` (`MSB3073` exit `9009` in `flutter_inappwebview_windows_DEPENDENCIES_DOWNLOAD.vcxproj`) on Windows developer machines without standalone `nuget.exe` on `PATH`: added `_ensure_windows_nuget_executable()` checking `UTHELPER_NUGET_EXE`, `PATH`, Chocolatey/WinGet/Scoop shims, and `%LOCALAPPDATA%\UTHelper\build-tools\nuget\v7.3.1\nuget.exe` (with fallback to `build/.tools/nuget/v7.3.1/nuget.exe`), auto-downloading official `nuget.exe` `v7.3.1` over HTTPS (`_HttpsOnlyRedirectHandler`) and verifying its `MZ` PE header + SHA-256 (`08ec6563b4a1ddd113d42531067539ffcd0c2d9632d839ad4eb58a0d5ddf1919`) before prepending to `build_env["PATH"]`.
  - Added `_clear_stale_windows_cmake_nuget_cache()` to evict `build/flutter/build/windows` whenever an earlier failed run cached `NUGET-NOTFOUND` in `CMakeCache.txt`, raised `_QUIZ_CLIENT_BUILD_TIMEOUT_SECONDS` from `600` to `1800` to accommodate cold `serious_python` + CMake/MSVC compilation, and verified `ensure_windows_quiz_client()` live end-to-end on Windows 11 26H2 + Visual Studio Build Tools 2026 (`VC\v180`) producing `build/windows/UTHelper.exe`.
- **Settings Theme Dirty State & Navigation Tab-Switch Confirmation Guard (`src/gui/components/settings_view.py`, `src/gui/app_controller.py`, `tests/test_settings_grid_navigation.py`, `tests/test_rail_navigation.py`)**:
  - Updated `SettingsView._on_theme_select()` and `_handle_reset_defaults()` to recompute `self._unsaved_dot.visible = self.has_changes()`, refresh `self._update_save_button_state()` (unlocking `"Lưu thay đổi"` when selecting a new theme and relocking `"Đã lưu"` when reverting to baseline), and keep color preview swatch squares synced via `_sync_color_swatch_boxes()`.
  - Added `SettingsView.request_close(on_closed=...)` and guarded `AppController._navigate_destination()` when `settings_view.visible` is `True`: clicking `"settings"` again preserves unsaved edits without reloading, leaving clean Settings reconciles persisted theme/urgencies via `_leave_settings_and_navigate()`, and leaving dirty Settings snaps `AdaptiveNavShell` (`NavigationRail` & `NavigationBar`) back to `"settings"` while presenting the `"Chưa lưu cài đặt"` confirmation dialog (`Hủy` stays in Settings; `Bỏ thay đổi` reverts baseline theme and navigates to target tab; `Lưu` persists settings and navigates to target tab).
- **`Tổng quan` Dashboard UI Redesign & `ActivityCard` Hierarchy Polish (`src/gui/app_controller.py`, `src/gui/components/activity_card.py`, `tests/test_desktop_window_header.py`, `tests/test_activity_badges.py`, `tests/test_gui_app_controller.py`)**:
  - Removed the redundant 4-card rounded KPI stat row (`_build_stat_row` / `_stat_row` / `_update_stat_tiles`: `Khẩn cấp` / `Sắp đến hạn` / `An toàn` / `Quá hạn`) and hidden the duplicate bottom `_footer` counter strip so the activity stream starts immediately without visual clutter.
  - Unified `_build_dashboard_header()` across wide desktop (`>=980px`), compact desktop (`600..979px`), and mobile (`<600px`): paired crisp `"Tổng quan"` title + live `SyncStatusIndicator` on the left with a contextual `"Xóa lọc"` button (`_reset_filters_btn`) and tactile bordered `"Làm mới"` (`refresh_btn`) button on the right (restoring missing Refresh access on wide desktop and removing duplicate navigation icons already served by `AdaptiveNavShell`).
  - Locked `_header_container`, `_update_banner`, `_filter_container`, `_content_area` + `ActivityCard`, and `_sidebar_title` + `TodaySchedulePanel` onto a single pixel-exact horizontal keyline (`16px + gutter` desktop / `12px` mobile), added an inline search clear button (`_search_clear_btn`) + empty-state `"Đặt lại bộ lọc"` action (`_empty_clear_filter_btn`), and clarified the activity-type filter trigger label from `"Tất cả"` to `"Loại bài"`.
  - Refined `ActivityCard`: replaced `1px` solid wireframe badge boxes with soft translucent semantic pills (`with_opacity(0.11, color)`), suppressed duplicate `"ĐANG MỞ"` / `"QUÁ HẠN"` lifecycle chips while preserving `"CHƯA MỞ"` / `"SẮP MỞ"` / `"NỘP MUỘN"`, and calmed completed items (`Đã làm` / `Đã nộp` / `Đã chấm`) to use neutral `C.BORDER` card framing without redundant urgency/progress chrome so active unsubmitted deadlines stand out immediately across all 9 themes.
- **Verification**:
  - `pytest tests extensions/flet_uth_quiz/tests extensions/flet_uth_background_sync/tests -q --tb=short`: **2926 passed, 25 skipped** (0 failed).
  - `ruff check src tests scripts extensions/flet_uth_quiz extensions/flet_uth_background_sync`: **All checks passed!**.
  - Live Windows source checkout build (`ensure_windows_quiz_client` on Windows 11 26H2 + Visual Studio Build Tools 2026 `VC\v180` + verified `nuget.exe v7.3.1`): `build/windows/UTHelper.exe` built & verified (`exit 0`).
  - Live Flet Web + Playwright visual smoke verification (`steel_light` Desktop `1280x820` and Mobile `390x844`): verified removal of the 4 KPI stat cards, pixel-exact horizontal alignment, unified header Refresh button, and calm completed vs active `ActivityCard` hierarchy.

## Post-M4 Bugfix & UX Polish: Untimed Quiz Detail Crash, Settings-to-Tab AnimatedSwitcher Invariant & Card Hover/Selection State (2026-11-22)

- **Fix `"Không thể tải chi tiết đầy đủ"` Crash on Untimed Quizzes & Null Metadata (`src/gui/components/detail_view.py`, `src/core/data_orchestrator.py`, `src/gui/app_controller.py`, `tests/test_app_controller_detail_navigation.py`)**:
  - Diagnosed from live `app.log` traceback (`DetailView.update_detail` line `1410`): `ActivityDetail` defaults `attempts_allowed: Optional[str] = None` and `time_limit: Optional[str] = None`, causing `time_limit not in info` to raise `TypeError: 'in <string>' requires string as left operand, not NoneType` on every untimed Moodle quiz with `quiz_info` entries (and silently dropping `quiz_info` when `attempts_allowed` or `time_limit` was `""`). Normalized both fields safely and guarded `if attempts and attempts in info` / `if time_limit and time_limit in info`.
  - Hardened `DetailView.show_loading()` and `DetailView.update_detail()` against `details=None`, string/numeric/ISO `cutoff_date` (`_parse_cutoff_datetime`), `datetime` `open_time` (`_coerce_open_time_str`), and `None` fields in `attendance_records`, harmonized `DetailView._badge_ctrl` to soft tinted semantic pills, and guarded `DataOrchestrator._fetch_detail_via_ws()` to skip `site_identity == "thnn"` / `thnn.ut.edu.vn` URLs so THNN `cmid`s are never sent to `courses.ut.edu.vn` WS.
- **Fix `Settings -> Bảng điểm / Môn học / Lịch` Navigation & `AnimatedSwitcher` Visibility Invariant (`src/gui/app_controller.py`, `src/gui/view_manager.py`, `tests/test_rail_navigation.py`)**:
  - Diagnosed from retained diagnostic envelope `be36b20a-7296-49a2-b685-cbb463cf6ac4`: `_leave_settings_and_navigate()` previously set `settings_view.visible = False` and called `_update_footer()` -> `page.update()` *before* switching `tab_switcher.content` away from `settings_view`, triggering Flet's `ValueError('AnimatedSwitcher.content must be provided and visible')` and aborting navigation before `_show_grades()` ran.
  - Extracted `_perform_destination_navigation()`, added `update_page: bool = True` to `_refresh_ui()` / `_update_footer()`, and reordered all `ViewManager` tab transitions (`show_dashboard`, `show_courses`, `show_calendar`, `show_settings`, `show_grades_loading`, `show_course_grades_loading`, `close_*`) to set `target_view.visible = True` and `tab_switcher.content = target_view` *before* hiding outgoing views, guaranteeing `tab_switcher.content.visible is True` at every `page.update()`.
- **Add `ActivityCard` Pointer Hover & Active Split-View Selection State (`src/gui/components/activity_card.py`, `src/gui/app_controller.py`, `src/gui/view_manager.py`, `tests/test_activity_badges.py`)**:
  - Added `on_hover` elevation (`C.SURFACE_HOVER`, subtle accent border & soft shadow) and `set_selected(bool)` active open state (`1.5px C.ACCENT` border, `4px C.ACCENT` indicator bar, soft shadow, and `"Đang xem ›"` pill) to `ActivityCard`.
  - Wired `AppController._set_selected_activity()` / `_clear_selected_activity()` across `_show_detail_async()`, `_refresh_ui()`, `_render_cards_only()`, and `ViewManager._clear_detail_layer()` / `close_detail()` so split-view desktop clearly highlights the card currently open in `DetailView` and clears selection automatically on close or tab switch.
- **Verification**:
  - `ruff check src tests scripts extensions/flet_uth_quiz extensions/flet_uth_background_sync`: **All checks passed!**.
  - `pytest tests extensions/flet_uth_quiz/tests extensions/flet_uth_background_sync/tests -q --tb=short`: **2929 passed, 26 skipped** (0 failed).
  - Live Flet Web + Playwright verification (`1280x820` `steel_light`): verified untimed quiz detail rendering without error banner, `"Đang xem ›"` selected card & hover state in split-view, and clean `Settings -> Bảng điểm` transition.

## Post-M4 Bugfix: `DetailView` Header `Semantics.content` Red Flash on Card Open (2026-11-22)

- **Fix `Semantics.content must be provided and visible` Flash (`src/gui/components/detail_view.py`, `tests/test_app_controller_detail_navigation.py`)**:
  - Diagnosed from user screenshot on card open: `DetailView._init_layout()` previously wrapped `self._header_open_btn` inside an anonymous `ft.Semantics(label="Mở bằng trình duyệt ngoài", button=True, content=self._header_open_btn)` whose `visible` remained `True`, while `DetailView.show_loading()` set `self._header_open_btn.visible = False` during the ~0.2–0.4s `fetch_full_details` round-trip (and `update_detail()` kept `self._header_open_btn.visible = False` when `browser_available` was `False` or `_embedded_in_pane` was `True`). On the Flutter client (`flet 0.86.5`), `SemanticsControl` checks `content != null && content.isVisible` and rendered the red `ErrorControl("Semantics.content must be provided and visible")` chip in the top-right header.
  - Stored `self._header_open_semantics` with initial `visible=False` matching `self._header_open_btn.visible = False`, and added `DetailView._set_header_open_visible(target_view, visible)` so showing enables `btn.visible = True` before `semantics.visible = True` and hiding disables `semantics.visible = False` and `btn.visible = False` across `show_loading()` and `update_detail()`.
  - Audited all `ft.Semantics(...)` and `visible_control()` wrappers across `src/gui/` and confirmed no other control toggles inner `.content.visible = False` while leaving an outer `ft.Semantics` visible.
  - Added `test_detail_view_never_leaves_visible_semantics_with_hidden_content` in `tests/test_app_controller_detail_navigation.py` walking the entire `DetailView` control tree across `init`, `show_loading`, `update_detail` (valid & empty URLs), and `embedded_in_pane=True`.
- **Verification**:
  - `ruff check src tests scripts extensions/flet_uth_quiz extensions/flet_uth_background_sync`: **All checks passed!**.
  - `pytest tests extensions/flet_uth_quiz/tests extensions/flet_uth_background_sync/tests -q --tb=short`: **2930 passed, 26 skipped** (0 failed).

## Post-M4 UI/UX Redesign & WebView Integration: `ScheduleWeekView` Toolbar, Bold Today Column, Custom Session Detail Modal & Native In-App WebView (2026-11-22)

- **`ScheduleWeekView` Toolbar & Bold Current-Day Highlight (`src/gui/components/schedule_week_view.py`, `tests/test_schedule_week_view.py`)**:
  - Replaced plain `"Tuần trước"` / `"Tuần sau"` text buttons with a bordered stepper container (`_stepper_box`) pairing `44x44` `CHEVRON_LEFT_ROUNDED` / `CHEVRON_RIGHT_ROUNDED` `IconButton`s (`ft.Semantics` & `tooltip` switching between `"Tuần trước"`/`"Tuần sau"` on desktop and `"Ngày trước"`/`"Ngày sau"` on narrow layouts) and a single-line `"Hôm nay"` pill button.
  - Replaced `"Tải lại lịch học"` text button with a `44x44` `REFRESH_ROUNDED` `IconButton` inside a bordered `C.SURFACE` square (`_refresh_action_box`, matching `Tổng quan`) anchored at the right corner of a non-wrapping `MainAxisAlignment.SPACE_BETWEEN` `_nav_row` aligned with the `14px` horizontal grid keylines.
  - Strengthened the current-day column highlight in `_render_week_body()`: today's header uses solid `C.ACCENT` background with `C.ON_ACCENT` `W_700` weekday/date labels (meeting WCAG AA across all 9 themes) and wraps the column in a `1.5px C.ACCENT` border with `with_opacity(0.08, C.ACCENT)` tinted wash.
- **Custom `"Chi tiết buổi học"` & `"Đề cương chi tiết học phần"` Modals (`src/gui/components/schedule_week_view.py`)**:
  - Replaced the unstyled Portal-copy card and fixed `460px` dialog height (which left large empty bottom whitespace) with an intrinsic `AlertDialog(scrollable=True)` (`content_padding=0`, `C.BG` shell + `C.SURFACE` cards): header eyebrow `"CHI TIẾT BUỔI HỌC"` + semantic phase badge (`Sắp diễn ra` / `Đang học` / `Đã kết thúc` / `Tạm ngưng`) + `44x44` close `X`, hero subject + `Mã lớp` / `Mã HP` chips, structured `THỜI GIAN` / `PHÒNG HỌC & CƠ SỞ` / `GIẢNG VIÊN` / `GHI CHÚ` rows with `34x34` soft-tinted icon badges, bordered `"Đề cương chi tiết học phần"` button (with back-to-detail navigation and `ft.Markdown` `on_tap_link` opening links in-app), and prominent primary `"Mở khóa học LMS"` / `"Truy cập Zoom"` buttons cleanly separated from `44x44` external-browser `OPEN_IN_NEW_ROUNDED` boxes (plus automatic inline `https://` link extraction from `room`/`note`).
- **Cross-Platform In-App WebView Overlay for Schedule & Detail Links (`src/gui/app_controller.py`, `src/gui/view_manager.py`)**:
  - Diagnosed why links in `"Chi tiết buổi học"` previously launched the external browser on Windows: `InAppWebViewDialog` lacked Windows WebView2 support (`supports_native_webview` returned `False` on Windows and rendered an external-browser fallback prompt), and the old inline external icon sat on the right edge of the `LMS` row.
  - Added `_app_webview_host` / `_app_webview_pane` to `AppController`'s `main_stack` overlays so `_open_url_in_app()` pops any active modal dialog and mounts `CoursesWebViewPane` (`WindowsWebView2Dock` Edge WebView2 on Windows + `flet_webview.WebView` on Android/iOS/macOS), injecting authenticated Moodle `session_client` + `preview_server` for `courses.ut.edu.vn` / `thnn.ut.edu.vn` URLs (`moodle_site_from_url`), handling history/close on `Escape`/Back (`_navigate_back`), syncing bounds on resize, and disposing cleanly across tab switches, account switches, and shutdown.
- **Verification**:
  - `ruff check src tests scripts extensions/flet_uth_quiz extensions/flet_uth_background_sync`: **All checks passed!**.
  - `pytest tests extensions/flet_uth_quiz/tests extensions/flet_uth_background_sync/tests -q --tb=short`: **2933 passed, 26 skipped** (0 failed).
  - Live headless Flet Web + Chrome DevTools visual smoke (`steel_light` Desktop `1280x820`, Mobile `390x844`, and open `"Chi tiết buổi học"` modal): verified single-line toolbar alignment, right-corner Refresh icon, solid `C.ACCENT` today highlight, and compact custom session detail modal.

## CI Hardening: Manual `workflow_dispatch` Installable Debug-Test ARM64 APK Option (2026-11-22)

- **Branch & Scope**: `ci/android-manual-test-apk` — `.github/workflows/build-android.yml`, `tests/test_release_hardening.py`, `docs/architecture/refactoring-log.md`.
- **Changes**:
  - Extended `workflow_dispatch.inputs` in `.github/workflows/build-android.yml` with `apk_arch` (`arm64-v8a` default / `universal`), `apk_signing` (`debug-test` default / `unsigned-diagnostic`), and `apk_namespace` (`isolated`=`com.uthelper.qa` default / `original`=`com.uthelper.uthelper`), while keeping `sign_upload` intact for CH Play AAB.
  - Strictly gated `debug-test` installable mode to `CHANNEL == apk_lts` and `GITHUB_EVENT_NAME == workflow_dispatch` (both in shell resolution and upload `if:` conditions), so all `pull_request` and `push` runs remain 100% unchanged (universal `com.uthelper.uthelper`, intentionally signature-invalidated with `UNSIGNED_DIAGNOSTIC_ONLY.txt` and verified non-installable via `apksigner verify`).
  - In `debug-test` mode, verified exact native ABI contents (`arm64-v8a`-only vs `universal`), verified valid Gradle debug signature via `apksigner verify --verbose --print-certs`, emitted companion `DEBUG_TEST_ONLY.txt` outside the APK, and uploaded `android-debug-test-<arch>-<namespace>-<sha>` without touching any production release signing secrets (`ANDROID_KEYSTORE_*` remains exclusive to `release.yml`).
  - Added regression test `test_android_manual_dispatch_supports_installable_debug_test_apk_without_weakening_pr_guardrails` in `tests/test_release_hardening.py`.
- **Verification**:
  - `python -m pytest tests -q --tb=short`: **2895 passed, 26 skipped** (0 failed).
  - `ruff check src tests scripts`: **All checks passed!**.
  - Validated `.github/workflows/build-android.yml` with `yaml.safe_load`, `bash -n`, embedded Python `ast.parse`, live bash/Python matrix simulation across `pull_request`/`push`/`workflow_dispatch`/`chplay` cases, and `scripts/validate_gitflow_pr.py --event-name pull_request --base develop --head ci/android-manual-test-apk` (accepted).

## Android Startup Crash Fix: Bump Retracted `jni 1.2.0` Override to `jni 1.2.1` (2026-11-22)

- **Branch & Scope**: `fix/android-jni-1.2.1` — `pyproject.toml`, `tests/test_release_hardening.py`, `docs/architecture/refactoring-log.md`.
- **Root Cause**:
  - Live device crash on Android launch: `java.lang.ClassNotFoundException: Didn't find class "Landroid/content/Context;"`.
  - Confirmed via run `45028377141` (`! jni 1.2.0 (overridden) (retracted, 1.2.1 available)`) and pub.dev tarball diff (`jni 1.2.0 -> 1.2.1`): `jni 1.2.0` (published 2026-11-18, retracted 2026-11-19) introduced `JType.className` and removed `L...;` descriptor stripping in `Jni.findClass()`. Older generated bindings such as `path_provider_android 2.3.1` (`lib/src/path_provider.g.dart:L7279`, `signature => r'Landroid/content/Context;'` without `className`) fell back to passing `"Landroid/content/Context;"` directly to `ClassLoader.loadClass`.
  - `jni 1.2.1` keeps `JReference.nonNullPointer` (required by `jni_flutter 1.1.0`) while restoring `L...;` descriptor stripping in `Jni.findClass()`.
- **Changes**:
  - Updated `[tool.flet.flutter.pubspec.dependency_overrides]` in `pyproject.toml` from `jni = "1.2.0"` to `jni = "1.2.1"`.
  - Added regression test `test_pyproject_pins_fixed_non_retracted_jni_override` in `tests/test_release_hardening.py`.
- **Verification**:
  - `pytest tests/test_release_hardening.py tests/test_chplay_packaging.py tests/test_repository_governance.py tests/test_release_metadata.py extensions/flet_uth_background_sync/tests extensions/flet_uth_quiz/tests -q --tb=short`: **168 passed** (0 failed).
  - `ruff check src tests scripts`: **All checks passed!**.

## Milestone 5: Rust + Tauri v2 + Native Mobile Migration Roadmap & ADR 0006 (2026-11-23)

- **Branch & Scope**: `docs/rust-tauri-native-migration-roadmap` (Feature F20, documentation-only milestone from `5714b64`) — `docs/adr/0006-rust-core-tauri-native-migration.md`, `docs/architecture/rust-migration-roadmap.md`, `docs/architecture/refactoring-plan.md`, `docs/architecture/refactoring-log.md`.
- **Post-M4 Baseline Captured (`5714b64`)**:
  - `src/`: **170 Python files / 85,669 lines** (`src/core/`: **68 files / 29,843 lines** with **13** `config` couplings and **4** `platform_utils` couplings; `src/gui/`: **70 files / 44,170 lines**; `src/notifiers/`: **8 files / 2,284 lines**; `src/platform_utils/`: **9 files / 3,712 lines**; `src/diagnostics/`: **10 files / 4,505 lines**).
  - `tests/`: **180 Python files / 84,682 lines**, plus `extensions/` tests (`3,003 passed, 26 skipped`).
  - Packaging ceiling: **110.7 MB** CH Play `.aab`, **65.09 MB** MS Store `.msix`, MSVC `STL1011` flags, `WindowsWebView2Dock` HWND polling, `jni = "1.2.1"` override (`flet-dev/flet#6919`).
- **Key Architectural Decisions (`ADR 0006` & `rust-migration-roadmap.md`)**:
  - **Shared Pure Core & Transitional Bridges**: Cargo workspace with `crates/uthelper-core` (0 `tauri`/`pyo3`/`uniffi` dependencies), `crates/uthelper-py` (`PyO3 >=0.27` with `Python::detach`/`attach` and native Python 3.14 support, `maturin` `abi3-py311`) behind a Python `BackendPort` protocol (Desktop/CI use Rust; Android Flet keeps pure-Python fallback during Phases 1–3), and `crates/uthelper-ffi` (`UniFFI`) for native mobile.
  - **Target UI Stacks**: PC = **Tauri v2 + Svelte 5 + Tailwind CSS v4** (`shadcn-svelte` + `Bits UI` + `LayerChart`, React 19 noted as fallback; `WEBKIT_DISABLE_DMABUF_RENDERER=1` on Linux WebKitGTK; MSIX `app_data_dir()` + AUMI toast registration); Android = **Kotlin + Jetpack Compose** (reusing `AndroidKeyStore` `CredentialVault.kt` [`CredentialVault` & `AppSecretVault`], `WorkManager`, `AlarmScheduler`, Room, and framework `PdfRenderer` API 21+ preserving `minSdk 23`); iOS = **Swift + SwiftUI** (`Keychain`, `BGTaskScheduler`, `UserNotifications`, `PDFKit`, `>= iOS 17.0` `WKWebsiteDataStore(forIdentifier:)`).
  - **Host Traits & Engineering Safety**: `HttpTransport` trait gated by Phase 0 live UTH Cloudflare TLS/JA3/JA4 spike (`wreq` BoringSSL vs `reqwest` vs host fallback; no mixing `boring-sys` + `openssl-sys`), `SecretStore` trait (avoiding deprecated `EncryptedSharedPreferences` and `tauri-plugin-stronghold` master-key friction), UniFFI explicit `CancellationToken` + `spawn_blocking` callbacks + `Result<T, CoreError>` / `catch_unwind` (`panic = "unwind"`) + 16 KB ELF alignment (`NDK >= r28`, `AGP >= 8.5.1`) + Swift `XCFramework` (`module.modulemap`).
  - **Preserved M1–M4 Parity & Viewer Strategy**: Preserves `F1–F19` contracts including M3 F15 "Hướng A" per-account cookie persistence & safe logout/account-switch purge (PC WebView2 `clear_all_browsing_data()` before close or close + bounded async retry/backoff `acct_*` delete + startup sweep; Quiz `cookies_for_url`/`delete_cookie` origin-only purge; Android process-global `CookieManager` origin-scoped Quiz cleanup), M4 Quiz warm cache & no forced fullscreen, Tauri `uth-preview://` (`register_asynchronous_uri_scheme_protocol` + `206` range slicing + `worker-src 'self' blob:`) retiring `LocalPreviewServer`, native PDF (`WebView2`/`pdf.js` fallback, `PdfRenderer`, `PDFKit`) + reused `src/assets/office_viewer/` over `pdfium` bloat (`~6.5–15 MB/ABI`), and ADR 0003/0004 release/store isolation.
- **Verification**:
  - `ruff check src tests extensions/flet_uth_quiz/src extensions/flet_uth_quiz/tests`: **All checks passed!**.
  - `python -m pytest tests/test_architecture_boundaries.py tests/test_repository_governance.py -q --tb=short`: **11 passed**.
  - `cd src && python -m pytest ../tests/ ../extensions/flet_uth_quiz/tests/ ../extensions/flet_uth_background_sync/tests/ -q --tb=short`: **3003 passed, 26 skipped**.

## CH Play Package Identity Unification (`io.github.chouwzi.uthelper`) & Reviewer Demo Sandbox (`uthelper_demo`) (2026-11-25)

- **Branch & Scope**: `feature/chplay-package-and-demo` — Mobile packaging & release gates (`pyproject.toml`, `src/core/distribution.py`, `src/platform_utils/android_updates.py`, `scripts/{release_metadata,verify_android_release,release_inventory}.py`, `scripts/verify_ipa_release.sh`, `scripts/{build_android,package_msix}.ps1`, `.github/workflows/{build-android,release,package-benchmark}.yml`), pure-Python Reviewer Demo Sandbox & service seams (`src/core/demo_sandbox.py`, `src/core/demo/*`, `src/core/{client,portal_client,data_orchestrator}.py`, `src/core/academic_radar/service.py`, `src/core/use_cases/submission_workflow.py`), thin GUI & native background guards (`src/platform_utils/background_sync.py`, `src/gui/core/utils.py`, `src/gui/components/login_dialog.py`, `src/gui/app_controller.py`, `src/gui/controllers/courses_coordinator.py`, `src/gui/components/detail_view.py`, `src/gui/components/detail/submission_presenter.py`, `src/gui/components/settings/account_section.py`, `src/gui/components/settings_view.py`), operator documentation (`docs/adr/0004-multi-channel-store-and-lts-distribution.md`, `docs/guides/store-distribution-submission.md`, `docs/testing/android-device-performance.md`), and tests (`tests/test_demo_sandbox.py`, `tests/test_demo_service_seams.py`, `tests/test_demo_gui_guards.py`, plus packaging/contract updates).
- **Mobile Package Identity (`io.github.chouwzi.uthelper`)**:
  - Unified `[tool.flet] org = "io.github.chouwzi"`, `[tool.flet.android] bundle_id = "io.github.chouwzi.uthelper"`, and `[tool.flet.ios] bundle_id = "io.github.chouwzi.uthelper"` across runtime deep links (`market://details?id=io.github.chouwzi.uthelper`), Android LTS updater metadata, APK/AAB/IPA verifiers, Schema 3 `release_inventory.py`, and CI workflows.
  - Preserved Windows WiX `UpgradeCode` GUIDs, `single_instance.py` (`com.uthelper.UTHelper`), Partner Center `MSSTORE_IDENTITY_NAME`, isolated QA/benchmark namespaces (`com.uthelper.qa`, `com.uthelper.benchmark`), internal Android Kotlin plugin namespace (`com.uthelper.backgroundsync`; `flet_uth_quiz` is pure Dart), and historical records in `docs/archive/**`.
- **Service-Boundary Reviewer Demo Sandbox & Thin GUI Guards**:
  - Added pure-Python `src/core/demo_sandbox.py` (`uthelper_demo`, constant-time PBKDF2-HMAC-SHA256 verifier without plaintext reviewer passwords in `src/`) serving date-relative (`datetime.now()`) Moodle WS/AJAX/HTML payloads, in-memory PDF/Markdown/ZIP lecture bytes, daily/weekly schedules, and 3-semester Academic Radar transcripts across all 5 real production tabs (`Tổng quan`, `Môn học`, `Lịch`, `Bảng điểm`, `Cài đặt`) with zero outbound `*.ut.edu.vn` traffic and read-only mutation errors (`src/gui/components/detail/submission_presenter.py`).
  - Normalized `uthelper_demo` input in `login_dialog.py` (keeping Approach B's clean student login UI without extra buttons) and `SettingsView` (`_handle_test_login` & `_save`); persisted credentials, updated `_baseline_snapshot`, and fired `_on_saved` on `Settings -> Tài khoản` `"Đăng nhập"` (`_handle_test_login`) so switching between `uthelper_demo` and real MSSVs re-namespaces all caches cleanly; added themed `view._demo_account_banner` in `account_section.py`; and guarded `SettingsView._do_test_latency` & `_do_test_moodle_connection` from issuing network pings in Demo Mode.
  - Hardened `AndroidBackgroundBridge` (`settings_payload()` forcing `"enabled": False`, `configure()` logging out, `import_activities()`/`cached_activities()` skipping the un-namespaced Room DB) and `AppController` (`_native_background_credentials()`, `_initialize_android_background`, `_perform_data_sync`, `_on_activity_status_changed`, `_complete_login_success`, `_reconcile_class_schedule_notifications`) so Android `WorkManager`/Room/Alarms and desktop deadline alerts stay completely inert for Demo data; enabled card detail warmup/hydration for verified demo sessions without `MOODLE_WS_TOKEN`; and blocked live `*.ut.edu.vn` WebView/external/Quiz launches across `AppController`, `CoursesCoordinator`, and `DetailView._open_quiz` with an informational SnackBar while keeping `LocalPreviewServer` (`127.0.0.1`) PDF/Office previews and non-UTH external links working.
  - Documented the Play Console **App access** reviewer instructions and legacy `v2.2.8`–`v2.5.0` `apk_lts` one-time reinstall note in `docs/guides/store-distribution-submission.md` and `ADR 0004`.
- **Verification**:
  - `ruff check src tests scripts extensions/flet_uth_quiz extensions/flet_uth_background_sync`: **All checks passed!**.
  - Full `pytest` suite after merging `origin/develop` (`3bedfc5` -> `264b750`): **3186 passed, 26 skipped** (0 failed).

## Differential Review & Zero-Trust Adversarial TDD Remediation (2026-11-25)

- **Branch & Scope**: `swarm/remediation-integrated` (from `264b750`, 38 touched files across 5 disjoint author/critic worktree slices + cross-slice integration commit):
  - **Slice 1 (`mobile-sec`)**: `src/platform_utils/{__init__,background_sync,windows_update}.py`, `src/notifiers/email.py`, `extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/android/src/main/kotlin/com/uthelper/backgroundsync/security/CredentialVault.kt`, `extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/android/src/test/kotlin/com/uthelper/backgroundsync/security/CredentialVaultTest.kt`, `extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/ios/Classes/UthBackgroundSyncPlugin.swift`, `tests/test_remediation_mobile_sec.py`.
  - **Slice 2 (`core-seams`)**: `src/core/{client,portal_client,data_orchestrator,demo_sandbox,sync_coordinator,today_schedule}.py`, `src/core/academic_radar/service.py`, `src/core/use_cases/submission_workflow.py`, `tests/test_remediation_core_seams.py`.
  - **Slice 3 (`gui-lifecycle`)**: `src/gui/app_controller.py`, `src/gui/components/{detail_view,settings_view,schedule_week_view}.py`, `tests/test_remediation_gui_lifecycle.py`.
  - **Slice 4 (`courses-cache`)**: `src/core/courses/preview_cache.py`, `src/gui/controllers/courses_coordinator.py`, `src/gui/core/utils.py`, `src/gui/components/courses/embedded_webview_host.py`, `tests/test_remediation_courses_cache.py`.
  - **Slice 5 (`pkg-ci-docs`)**: `src/core/update_manifest.py`, `src/platform_utils/android_updates.py`, `extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/android/build.gradle`, `docs/guides/store-distribution-submission.md`, `docs/adr/0004-multi-channel-store-and-lts-distribution.md`, `.gitignore`, `tests/test_remediation_pkg_ci.py`.
  - **Cross-Slice Integration**: `src/core/update_coordinator.py`, `src/gui/app_controller.py`, `tests/test_architecture_boundaries.py`, `tests/test_remediation_cross_slice_integration.py`, `docs/architecture/refactoring-log.md`.
- **Key Security, Lifecycle & Packaging Remediations**:
  - **Mobile/Desktop Security & TLS (`SEC-C01`, `SEC-C02`, `SEC-C04`, `SEC-C06`, `DEMO-05`, `DEMO-06`)**: Fixed PEP 730 iOS runtime detection (`_detect_is_ios`: `bool(getattr(sys_mod, "_IOS_", False)) or sys_mod.platform == "ios"`) so CPython 3.13/3.14 iOS builds hydrate Keychain and never lock out `save_settings()`; enforced `ssl.create_default_context()` (`CERT_REQUIRED`, `check_hostname=True`) and `app_password` error-log redaction in `EmailNotifier.notify()`; preserved `SEC-01` sealed read-only handoff DACLs (`_seal_handoff_readonly_dacl`) before and during elevated Windows updates while locking `ProgramData\UTHelper\{update_stage,update_status}` ahead of `$parentPid` wait, stamping decoupled `Read, Synchronize, Delete` DACLs on `$statusTmp`, rejecting corrupt/null `status.json` payloads in `_RELAUNCH_HELPER_SCRIPT`, and restoring owner `FullControl` post-status to remove `handoff-<hex>` without reparse traversal; evicted corrupted `AndroidKeyStore` aliases via `runCatching { keyProvider.deleteKey(KEY_ALIAS) }` in `AppSecretVault.readAll()`; skipped iOS notification authorization prompts when `enabled == false` in `UthBackgroundSyncPlugin.swift`; and short-circuited `sync_now()` while forcing `schedule_class_sessions([], False)` in `AndroidBackgroundBridge` under Demo Mode.
  - **Core Account Seams & Architecture Purity (`SEAM-01`, `SEAM-02`, `SEC-C03`, `SEC-C05`, `D-03`, `DEMO-08..10`)**: Unified `_account_state_lock` ordering across `DataOrchestrator.clear_caches()` and `_sync_account_scope()` (reading `_current_account_key()` inside the lock and incrementing `_course_grades_generation` under `_course_grades_lock`); isolated mismatched `MoodleClient.login_session()` probes from active `_cookie_jar`/`_sesskey`/`MOODLE_WS_TOKEN`, rejected explicit empty/unpaired credentials offline, aligned `MoodleClient.is_demo_mode` with `_is_demo_mode()`, and removed `from config import settings` from `SubmissionWorkflow` (restoring `core -> config` debt to 13 modules); enforced strict HTTPS UTH origin/URL validation (including bare `?`/`#` rejection) in `get_portal_token()` and `build_autologin_url()`; shared a thread-safe bounded 16-entry SHA-256-keyed PBKDF2 LRU (`verify_demo_credentials_cached`) across `MoodleClient` and `PortalClient`; blocked empty-password cache reads, `PortalAuthenticationError` stale-cache fallback, and cross-account password bleed in `AcademicGradeService`; and guarded `ActivitySyncCoordinator` and `TodayScheduleCoordinator` against `RuntimeError("Event loop is closed")`.
  - **GUI Account Lifecycle, Shutdown Isolation & Demo Guards (`D-01..03`, `D-05`, `D-06`, `SEAM-02`, `DEMO-01/02/04/09/10`)**: Added `DetailView.reset_for_account_switch()` (scrubbing submitted/selected files and modal filename fields), forwarded `expected_account_epoch` from both singleton `DetailView` and embedded `PaneAssignmentView` into `AppController._on_activity_status_changed()`, and split `_sync_generation` from `_account_epoch` so same-identity re-login preserves active `DetailView` instances without wedging `_is_uploading`; wrapped every step of `_prepare_async_shutdown()` and `_shutdown_for_exit()` in `_run_shutdown_step()`; prevented `is_logged_in=True` leakage across `_teardown_account_session` and failed post-login syncs; replaced raw `self.update()` in `SettingsView` `finally:` blocks with `self._safe_update(self)`, preserved exact password characters without `.strip()`, blocked external debug channel tests/grade alerts/legacy `DataCache` migration/standalone `ScheduleWeekView` UTH URLs in Demo Mode, restored `refresh_btn` on early exit, and added mid-step `_account_epoch` checks in `_fetch_moodle_course_grades_async`.
  - **Courses Preview Cache, NTFS Reparse Safety & Stacked Modal WebView Occlusion (`D-04`, `D-05`, `DEMO-03`, `DEMO-09`)**: Forwarded atomic `should_commit` through `PreviewFileCache.put_converted_pdf()`, serialized `LocalPreviewServer` viewer registration under `_preview_register_lock`, guarded `open_attachment_async` / `_load_pane_assignment_async` / `save_attachment_async` / `_open_external_async` against mid-flight account switches, purged `cache/images` on account switch via `clear_cached_description_images()` with Windows NTFS junction/reparse-point rejection (`_is_reparse_point_or_symlink`), short-circuited `pre_cache_description_images()` in Demo Mode, hardened `is_uth_lms_url()` (preserving literal path/query spaces and configured custom hosts while blocking authority/scheme/port/lookalike bypasses), normalized `webview2_account_profile_name()` with `.strip().casefold()`, and added per-dialog `token=` tracking in `set_global_webview_occlusion()` + `AppController` (`_call_modal_occlusion`) so closing an inner stacked modal via both action and `on_dismiss` never prematurely un-occludes an outer modal.
  - **Android `signer_identity` Pre-Download Fallback, Robolectric Mirror & Architecture Ratchet (`PKG-01..04`, `GATE-01`, `D-06`)**: Added pre-download Android `signer_identity` validation in `select_candidate()`, `AndroidPackageDownloader`, `AndroidPackageVerifier`, and `AndroidPackageLauncher` wired end-to-end through `UpdateCoordinator._perform_download()` (`MANUAL_DOWNLOAD_REQUIRED`) and `AppController._show_update_confirmation()` (`"Mở trang tải APK"` -> GitHub Releases without downloading 40–150 MB mismatched APKs, plus post-install `"package_mismatch"` -> `"Bản phát hành"` recovery); pinned `robolectric.dependency.repo.url` to `https://maven-central.storage-download.googleapis.com/maven2` in `flet_uth_background_sync/android/build.gradle`; removed the non-existent Terms dialog from Play Console `App access` Step 1, documented `v2.5.1` Android `apk_lts` & iOS `Sideloadly`/`AltStore` `CFBundleIdentifier`/Keychain migrations in `store-distribution-submission.md` and `ADR 0004`, added `uv.lock` to `.gitignore`, and upgraded `tests/test_architecture_boundaries.py` to scan `__init__.py` files, resolve relative imports, and ratchet `core -> config` (13) and `core -> platform_utils` (4) couplings.
- **Verification**:
  - `ruff check src tests scripts extensions/flet_uth_background_sync/src extensions/flet_uth_background_sync/tests extensions/flet_uth_quiz/src extensions/flet_uth_quiz/tests`: **All checks passed!**.
  - `pytest tests/test_architecture_boundaries.py -v`: **6 passed**.
  - `pytest tests extensions/flet_uth_background_sync/tests extensions/flet_uth_quiz/tests -q --tb=short`: **3329 passed, 26 skipped, 0 failed**.

## Default Light Theme Alignment & Minimal Credits UI Polish (2026-11-27)

- **Branch & Scope**: `fix/light-default-and-clean-credits` — `src/config.py`, `src/gui/core/{theme,theme_presets}.py`, `src/gui/view_models/settings_form.py`, `src/gui/components/settings/{credits_section,theme_section}.py`, `src/gui/components/settings_view.py`, `src/gui/app_controller.py`, `tests/{test_theme_accessibility,test_settings_credits_and_version}.py`.
- **Changes**:
  - Standardized `DEFAULT_THEME = "steel_light"` across `Settings`, `SettingsFormSnapshot`, `theme.py` (`C` initial tokens, `apply_theme`, `load_theme_from_settings`, `set_page_theme`), `SettingsView` (`_selected_theme`, `_apply_theme_colors`, `_handle_reset_defaults`), `theme_section.py`, and `AppController` (`ft.ThemeMode.LIGHT`); promoted `"steel_light"` (`"Cool slate - mặc định"`) to index 0 of `THEME_ORDER` while updating `"midnight_blue"` description, and aligned default `COLOR_*` fields (plus untouched legacy color migration on `"steel_light"`) with WCAG AA light tokens.
  - Simplified `src/gui/components/settings/credits_section.py` (`Giới thiệu`) to remove verbose role/contribution descriptions on both Founder (`Tác giả chính`: `Nguyễn Trần Đình Chương` / `@Chouwzi` + `GitHub`) and Community Contributors (`Đóng góp cộng đồng`: names/handles only), keeping clean single-line layout across Desktop and 375px Mobile viewports.
- **Verification**:
  - `uv run ruff check src tests`: **All checks passed!**.
  - `pytest tests -q --tb=short`: **3443 passed, 26 skipped, 0 failed** (verified in live Flet Web Desktop + Mobile browser renders).

## Hotfix 2.6.2 (PDF Knockout Transparency, Mobile PPTX Wingdings & Scroll Speed) & Hotfix 2.6.3 (Windows Tray Close, Default Shortcuts, Legacy Cleanup & Autostart Hardening) (2026-11-27)

- **Branch & Scope**:
  - `hotfix/2.6.2` -> `main` (`PR #144`) & `develop` (`PR #145`).
  - `hotfix/2.6.3` — `src/main.py`, `src/gui/tray.py`, `src/gui/app_controller.py`, `src/gui/controllers/autostart_settings.py`, `src/notifiers/windows.py`, `src/platform_utils/windows_update.py`, `packaging/windows/{Package.wxs,Bundle.wxs,BundleTheme.xml,BundleTheme.wxl,cleanup_legacy_installs.ps1,UTHelper.Package.wixproj,UTHelper.Bundle.wixproj}`, `pyproject.toml`, `README.md`, `docs/README.md`, `docs/releases/2.6.3.md`, `tests/{test_hotfix_windows_tray_installer_autostart,test_release_metadata,test_settings_credits_and_version}.py`.
- **Changes**:
  - **Close-to-Tray (`_handle_window_close_request` & `TrayApp.is_ready`)**: Routed the custom desktop window header `X` button (`_exit_from_window_header`) through `_handle_window_close_request()` alongside `_on_window_event()`, hiding to the system tray with a one-time balloon notification when `settings.MINIMIZE_TO_TRAY` is enabled and `TrayApp.is_ready` is true, and safely exiting instead of creating an invisible headless process when the tray is unavailable.
  - **Default-Checked Desktop & Start Menu Shortcuts (`BundleTheme.xml`, `Bundle.wxs`, `Package.wxs`)**: Added pre-checked `InstallDesktopShortcut` and `InstallStartMenuShortcut` (`Value="1"`) Burn variables and checkboxes on the WiX v7 setup `Install` page, wired to secure MSI properties `INSTALLDESKTOPSHORTCUT="1"` and `INSTALLSTARTMENUSHORTCUT="1"`.
  - **Legacy Version Removal & Single Start Menu Shortcut Hygiene (`cleanup_legacy_installs.ps1`, `WindowsNotifier`, `windows_update.py`)**: Stamped `System.AppUserModel.ID = "UTHelper.App"` directly on the MSI `StartMenuUTHelper` shortcut; replaced `WindowsNotifier._ensure_shortcut` with `reconcile_windows_start_menu_shortcuts()` (never creating bare `python.exe` shortcuts and purging duplicate per-user Start Menu / Startup / Desktop `.lnk` entries when the per-machine MSI shortcut exists); added post-commit `CleanupLegacyInstalls` (`After="InstallFinalize"`) to silently uninstall legacy Inno Setup versions (`<= v2.4.1`) and remove stale per-user shortcuts; and taught `read_install_channel()` to detect registered WiX Burn bundles (`BURN_UPGRADE_CODE`) so in-app updates use `bootstrapper` and remove superseded Burn bundles cleanly.
  - **Windows Autostart Hardening (`src/main.py`, `app_controller.py`, `autostart_settings.py`)**: Normalized packaged Windows `cwd` to the executable directory when launched from `C:\Windows\System32` at logon, retried `TrayApp.setup()` on `autostart_launch` for slow taskbar startup, blocked source/dev Python launches from clobbering `HKCU\...\Run\UTHelper`, and cleaned up foreign/stale `Run\UTHelper` entries when `START_WITH_WINDOWS` is disabled.
- **Verification**:
  - Real WiX v7 builds (`UTHelper.Package.wixproj` + `UTHelper.Bundle.wixproj`): **0 warnings, 0 errors**.
  - `uv run ruff check src tests scripts`: **All checks passed!**.
  - Full `pytest` suite (`tests/`): **3457 passed, 26 skipped, 0 failed**.

## Release v2.7.0: Unified Mobile/PC Calendar & Schedule, Grades Modal Scroll Pinning, UTH Maintenance Detection, Desktop WebView2 Occlusion/Speed, Submitted/THNN Notification Precision & Multi-Channel Sentry (2026-11-28)

- **Branch & Scope**:
  - `swarm/v270-integrated` (canonical release `2.7.0`, `build_number = 2007000`) integrating:
    - **Desktop WebView2 Occlusion & Speed (`71e4094`, `5c3fce2`)**: `src/gui/components/courses/{embedded_webview_host,webview_pane,document_reader_view}.py`, `src/gui/controllers/courses_coordinator.py`, `src/gui/app_controller.py`, `tests/test_embedded_webview_window_binding.py`.
    - **Unified `Tháng` | `Tuần` Calendar & Schedule (`swarm/v270-calendar-ui` -> `e33ae18`)**: `src/gui/components/{calendar_view,schedule_week_view}.py`, `tests/{test_calendar_view_ux,test_schedule_week_view}.py`.
    - **Grades Instant Modal Scroll Pinning & Stale-Cache Preservation (`swarm/v270-grades-scroll` -> `74a89bd`)**: `src/gui/components/grade_overview_view.py`, `src/gui/components/academic_radar/radar_card.py`, `tests/test_grade_overview_view.py`.
    - **UTH Nightly Maintenance (`01:00–04:00 UTC+7`) Detection & Resilience (`swarm/v270-uth-maintenance` -> `dd4570a`, `fca0787`)**: `src/core/{maintenance,portal_client,client,moodle_service,data_orchestrator,today_schedule}.py`, `src/core/academic_radar/service.py`, `src/gui/app_controller.py`, `tests/test_uth_maintenance.py`.
    - **Multi-Channel Sentry (`release` + `develop` + `IPA_LTS` + Package Format Tags) (`swarm/v270-sentry-channels` -> `8d82904`)**: `src/core/distribution.py`, `src/diagnostics/{release_config,models,redaction,runtime,transport}.py`, `scripts/{release_metadata,generate_public_runtime_config}.py`, `scripts/build_android.ps1`, `.github/workflows/{release,build-android,build-ios,build-msstore,package-benchmark}.yml`, `tests/test_sentry_distribution_channels.py`.
    - **Submitted-Activity & THNN Notification Precision (`swarm/v270-notif-submitted` -> `7b76c01`)**: `src/core/{activity_status,data_orchestrator,notification_policy,notification_types,ws_functions}.py`, `src/core/courses/cache_store.py`, `src/gui/{app_controller,components/courses/activity_views,controllers/courses_coordinator,controllers/refresh_coordinator}.py`, `extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/android/src/main/kotlin/com/uthelper/backgroundsync/{data/ForegroundActivityImporter,network/MoodleWsClient,notification/NotificationPolicy,worker/MoodleSyncWorker}.kt`, `extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/android/src/test/kotlin/com/uthelper/backgroundsync/notification/SubmittedAndThnnNotificationTest.kt`, `extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/ios/Classes/UthBackgroundSyncPlugin.swift`, `tests/test_submitted_notification_simulation.py`.
    - **Cross-Slice Wiring & Canonical `2.7.0` Release Bump (`f1c15c2`, `c4e5ff7`, HEAD)**: `src/gui/app_controller.py`, `pyproject.toml`, `README.md`, `docs/README.md`, `docs/releases/2.7.0.md`, `docs/architecture/refactoring-log.md`, `tests/{test_uth_maintenance,test_release_metadata,test_settings_credits_and_version}.py`.
- **Changes**:
  - **Unified `Tháng` | `Tuần` Calendar & Fixed `172px` PC Schedule Cards**: Replaced the 3-mode PC / 2-mode Mobile split and mobile `"Lịch học"` header button with a single 2-mode `Tháng` | `Tuần` segmented control (`no_wrap=True`, `padding=symmetric(horizontal=16)`) embedding `ScheduleWeekView(embedded_in_calendar=True)` on both Desktop and Mobile while preserving `self._view_mode = "schedule"` compatibility. Added a `T2..CN` 7-day strip + interleaved Moodle deadline cards in narrow `<920px` `Tuần` agenda mode, `height=_WEEK_SESSION_CARD_HEIGHT` (`172px`) uniform session cards with `2`-line `ELLIPSIS` clamping in wide 7-column mode, cancellation-safe `hydrate_and_ensure_weeks` (`_loading` cleanup on `CancelledError` + same-target task reuse), and viewport width forwarding from `AppController._apply_responsive_layout`.
  - **Grades Pre-Modal Scroll Lock, Account Reset & Stale Banner**: Captured live scroll offset via `on_scroll` (`throttle_interval=16`) with a monotonic `20ms` post-`scroll_to` cooldown + deferred follow-up pin (`_schedule_post_pin_unlock`), wrapped all 4 modal launchers (`_show_planner_dialog`, `_show_gpa_detail`, `_open_course_detail`, `AcademicRadarCard._open_metric_sheet`) with `_run_preserving_scroll` (`ft.ScrollKey("grades_overview_root")`), added `GradeOverviewView.reset()`/`clear()` for clean account teardown, and retained rendered transcript data with a WCAG AA `_stale_banner` when manual/retry refresh fails.
  - **UTH Maintenance Window (`01:00–04:00 UTC+7`) Classification & Session Preservation**: Added pure-stdlib `src/core/maintenance.py` (`UthMaintenanceNotice`, `UthMaintenanceError`, `classify_uth_maintenance_response`, `extract_uth_maintenance_notice`, `merge_maintenance_notices`, `UTC+7` midnight reopen calculation, bounded 64KB/256KB gzip reader, Cloudflare exclusion). Wired `PortalMaintenanceError` (`PortalClient` preserving `_token`), `MoodleClient` (preserving `MOODLE_WS_TOKEN` and `_sesskey`), `MoodleService`, `DataOrchestrator.sync_result`, `TodayScheduleCoordinator` & `AcademicGradeService` (preserving cached schedules/grades), and `AppController` (`_maintenance_banner`, once-per-window `_show_maintenance_dialog` with `WebView2` occlusion, `force=True` on manual refresh / WebView / Quiz launch).
  - **Submitted-Activity & THNN Notification Precision Across Desktop, Android & iOS**: Added pre-dispatch Moodle WS status hydration (`notification_status_hydration_candidates` + `apply_pre_dispatch_status_hydration` with cancellation early-abort) before `save_server_snapshot` / `import_activities` / `notifier.dispatch` so unverified `action_events` `'new'` items never fire false alerts; resolved team/group submissions (`teamsubmissionstatus`) and direct lecturer gradebook grading (`gradingstatus == "graded"` / `feedback.grade`) in both Python (`DataOrchestrator._fetch_one_activity_status`, `activity_status.py`) and Android (`MoodleWsClient.kt`); isolated `site_kind` (`courses` vs `thnn` with receipt-compatible `ActivityNotification.key`) so `unknown` blocks only WS-verifiable Courses modules (`/mod/assign/`, `/mod/quiz/`) while keeping THNN calendar deadlines and Courses `mod_scorm`/`mod_lesson` deadlines eligible; promoted completed THNN modules from `CourseCacheStore` (`completed_cmids_for_source("thnn")`) and `QuizActivityView` (`_forward_quiz_status_with_epoch`); preserved unexpired foreign-site (`thnn:*`) Room rows across `MoodleSyncWorker` runs while blocking stale `"not_submitted"` carry-over on transient WS status failures; and aligned iOS `UthBackgroundSyncPlugin.swift` status/module filtering without altering Dashboard `[ NỘP MUỘN ]` late-submission display.
  - **Multi-Channel Sentry Telemetry & `IPA_LTS`**: Added `DistributionChannel.IPA_LTS = "ipa_lts"`, extended `diagnostics-config.json` to Schema v2 (`build_environment`, `package_format`) with full Schema v1 backward compatibility, omitted unset fields via `@model_serializer(mode="wrap")` on `DiagnosticContext`/`DiagnosticReport`, refined Windows `exe_lts` `exe_msi` into `"exe"` vs `"msi"` via `read_install_channel()`, ignored `UthMaintenanceError` in `DiagnosticRuntime._record_exception`, emitted `dist` + `distribution_channel`/`package_format`/`build_track` tags in `transport.py`, and updated all CI workflows and `build_android.ps1` on single lines (`environment: release` on `getsentry/action-release`).
- **Verification**:
  - `ruff check src tests scripts extensions/flet_uth_quiz/src extensions/flet_uth_quiz/tests extensions/flet_uth_background_sync/src extensions/flet_uth_background_sync/tests`: **All checks passed!**.
  - Android Gradle Robolectric unit tests (`extensions/flet_uth_background_sync` `:testDebugUnitTest`): **BUILD SUCCESSFUL**.
  - Full `pytest` suite (`tests`, `extensions/flet_uth_quiz/tests`, `extensions/flet_uth_background_sync/tests`): **3604 passed, 27 skipped, 0 failed**.

## PR #143 Calendar Schedule Highlight Regression (2026-11-27)

- Added a regression test that hooks `page.update()` and verifies the schedule
  tab is already transparent while rendering both Week and Month after leaving
  Schedule mode.
- **Verification (local Windows, Python 3.12)**:
  - `python -m pytest tests/test_calendar_week_view.py -q --tb=short`: **45 passed**.
  - `ruff check src tests`: **All checks passed**.
  - `python -m pytest tests -q --tb=short`: **3436 passed, 38 skipped, 3 failed**.
    The failures were in unrelated cache/Quiz tests:
    `test_default_user_data_dir_and_filename_sanitization`,
    `test_live_safe_exam_browser_requirement_preserves_browser_recovery`, and
    `test_late_old_session_error_cannot_clear_new_open_pending_cookies`.
- After syncing `develop` on 2026-11-28, the calendar-focused suite passed again:
  **52 passed**; `ruff check src tests`: **All checks passed**.

## Calendar Week-First Default & Schedule Month Date-Picker Popup (2026-11-28)

- **Branch & Scope**: `feature/schedule-month-date-picker` — `src/gui/components/{calendar_view,schedule_week_view}.py`, `tests/{test_calendar_week_view,test_schedule_week_view,test_theme_propagation}.py`, `docs/releases/2.7.0.md`, `docs/architecture/refactoring-log.md`.
- **Changes**:
  - **Week-First Mode Toggle & Default `Tuần` on Opening `Lịch` (`CalendarView`)**: Reordered `CalendarView._mode_toggle` pills to `[Tuần, Tháng]` on Mobile and `[Tuần, Tháng, Lịch học]` on Desktop, changed `CalendarView.__init__` default `_view_mode` to `"week"` (pre-seeding lightweight 88px 7-day week strips on startup), and updated `CalendarView.show()` so clicking `Lịch` always opens on `Tuần` anchored to `date.today()` while preserving active mode across `DetailView` back navigation and background `update_data()` refreshes.
  - **Month Date-Picker Dialog on `ScheduleWeekView` (`_show_month_date_picker` & `_restore_control_focus`)**: Upgraded `ScheduleWeekView._week_label_box` to a focusable `ft.TextButton` (`44px` touch target, `Semantics` button, subtle chevron indicator refreshed in `update_theme()`) that opens a Monday-first Vietnamese month calendar `AlertDialog` (`Tháng M, YYYY`, `<`/`>` month navigation with year rollover, active week band highlight, selected day + today highlight, cached class dots, `"Hôm nay"` shortcut, and `Escape` dismiss) to jump directly to any chosen date/week on 1 click (`self._go(target)`), with defensive `_restore_control_focus` across all schedule dialogs so `on_dismiss` never fails on non-focusable or unmounted controls.
- **Verification**:
  - `ruff check src tests`: **All checks passed!**.
  - Full `pytest` suite (`tests/`): **3540 passed, 26 skipped, 0 failed** (3,609 passed across root + extension test suites).

## Fix Semester & Graduation GPA Planner Input Desync (`Prop.__set__`) & Remove Grades Header `Môn học` Action (2026-11-28)

- **Branch & Scope**: `fix/gpa-target-planner-and-grades-header` — `src/gui/components/academic_radar/{gpa_target_card,graduation_gpa_card,radar_card,overall_gpa_card}.py`, `src/gui/components/grade_overview_view.py`, `src/gui/app_controller.py`, `tests/{test_grade_overview_view,test_courses_app_integration}.py`, `docs/architecture/refactoring-log.md`.
- **Changes**:
  - **Root-Cause Fix for Unresponsive Semester/Graduation GPA Planner Inputs (`GpaTargetCard`, `GraduationGpaCard`)**: In Flet `0.86.5`, `@control` uses `@dataclass(eq=True)` and `Prop.__set__` short-circuits when `old == value`. Calling `_build_ui()` in `__init__` and again in `set_semester()` / `set_data()` while `_target_text == ""` produced a second `ft.Column` structurally equal (`==`) to the first, causing `Prop.__set__` to keep the first `Column` (and first `TextField` + `_result_col`) mounted on `self.content` while overwriting `self._target_field` and `self._result_col` with detached instances. Refactored both `GpaTargetCard` (with active semester indicator in hint text) and `GraduationGpaCard` to initialize their control trees once and mutate text/result controls in place across `set_semester()`, `set_data()`, `rebuild()`, and `_on_target_change()` (supporting both `e.data` and `e.control.value`), and guarded `AcademicRadarCard` / `OverallGpaCard` against `Prop.__set__` equality skips.
  - **Clean Up `GradeOverviewView` Header**: Removed the legacy `"Môn học"` header text button (`_courses_btn`) from `GradeOverviewView._header` and `AppController` wiring, leaving only `[Quay lại, Bảng điểm, Tính GPA mong muốn, Làm mới]`.
- **Verification**:
  - `ruff check src tests`: **All checks passed!**.
  - Targeted & integration suites (`test_grade_overview_view.py`, `test_courses_app_integration.py`, `test_academic_radar_*.py`, `test_theme_propagation.py`, `test_architecture_boundaries.py`, `test_repository_governance.py`): **All passed** (including live Flet `Session` + `msgpack` wire-level planner input test).

## PR #153 Calendar Suspended & Makeup Labels, Tab Today Reset & Differential-Review Fixes (2026-11-28)

- **Branch & Scope**: `codex/fix-schedule-suspended-label-overflow` — `src/gui/components/{calendar_view,schedule_week_view}.py`, `src/gui/core/{theme,theme_presets}.py`, `tests/{test_calendar_week_view,test_schedule_week_view,test_theme_accessibility}.py`, `docs/architecture/refactoring-log.md`.
- **Changes**:
  - **Diagonal `"Tạm ngưng"` / `"Học bù"` Watermarks & Compact `"Học bù"` Chip**: Replaced cramped inline suspended pills in `ScheduleWeekView._session_summary_card` with centered diagonal watermarks (`ignore_interactions=True`) and subtle card tints (`0.16` `CRITICAL` / `0.25` `MAKEUP_BG`), added a `"Học bù"` chip in `CalendarView._make_compact_session_row`, and switched narrow `<920px` cards (`height=None` inside scrollable `Column`) to `ft.StackFit.LOOSE` so Flutter `RenderStack` never forces infinite height.
  - **WCAG AA Theme-Aware `MAKEUP_BG` & `MAKEUP_TEXT` Tokens**: Added mode-appropriate makeup palette tokens (`#FDE68A` / `#854D0E` on light presets `steel_light` and `rose_light`; `#CA8A04` / `#FEF08A` on dark presets) and wired `apply_theme()` so all 9 themes meet `>= 4.5:1` contrast and live theme switching remaps mounted controls via `refresh_semantic_control_colors()`.
  - **Reset Calendar Tabs to Today (`_toggle_view_mode`)**: Selecting `Tuần`, `Tháng`, or `Lịch học` (including clicking the already-active tab) resets `CalendarView` date/week/month anchors and `_detail_filter_mode` (`"day"`), clears in-flight period swipe state when entering `"schedule"`, and anchors `ScheduleWeekView` to `date.today()`.
- **Verification**:
  - `ruff check src tests`: **All checks passed!**.
  - Full `pytest tests -q --tb=short` + calendar/schedule/theme regression suites: **All passed**.

## Privacy-Preserving Anonymous PostHog Product Analytics (2026-11-28)

- **Branch & Scope**:
  - `feature/posthog-analytics` integrating verified Slices A (`be7ea06`), B (`074f305`), C (`e2c4c7f`), and D (`telemetry-integrator`):
    - **Slice A — Zero-Dependency Analytics Core (`src/analytics/`)**: `src/analytics/{__init__,_fs_safety,identity,models,runtime,session,spool,transport,uuid7}.py`, `tests/test_analytics_{models,session_and_runtime,spool,transport,uuid7}.py`.
    - **Slice B — Public Build/Release Config & CI Verifiers**: `src/diagnostics/release_config.py`, `scripts/{build_android.ps1,generate_public_runtime_config.py,verify_android_release.py,verify_msix_release.ps1,verify_windows_bundle.py}`, `.github/workflows/{release,build-android,build-ios,build-msstore}.yml`, `tests/{test_architecture_boundaries,test_diagnostic_release_config,test_public_config_packaging}.py`.
    - **Slice C — User Consent, Settings Privacy Controls & ADR 0007**: `src/config.py`, `src/gui/view_models/settings_form.py`, `src/gui/components/{login_dialog,settings_view,terms_dialog}.py`, `src/gui/components/settings/privacy_section.py`, `docs/PRIVACY.md`, `docs/adr/0007-privacy-preserving-posthog-analytics.md`, `docs/guides/store-distribution-submission.md`, `tests/{test_config,test_config_extended,test_settings_form_snapshot,test_settings_view_state,test_terms_dialog}.py`.
    - **Slice D — Lifecycle/Presentation Telemetry Bridge & Integration**: `src/gui/controllers/telemetry_bridge.py`, `src/main.py`, `src/gui/{compact_desktop,app_controller,view_manager}.py`, `src/gui/controllers/courses_coordinator.py`, `src/gui/components/{detail_view,grade_overview_view,quiz_player_view}.py`, `tests/test_telemetry_bridge_integration.py`, `docs/architecture/refactoring-log.md`.
- **Changes**:
  - **Strict Clean-Architecture Isolation (`src/analytics/`, ADR 0007)**: Added a pure-stdlib + Pydantic v2 anonymous PostHog `/batch/` analytics engine (`$process_person_profile = False`, `$geoip_disable = True`, `$ip = None`, strict `extra="forbid"` allow-listed event schemas, `4 KiB` per-event cap, `512 KiB` / `20`-batch / `48`-hour `MAX_AGE` atomic local spool, single-thread `urllib` delivery worker with `HTTP 401` JSON permanent invalid-key disable, `HTTP 403` retryable backoff, `429 Retry-After` honor, and consent-epoch cancellation). Enforced bidirectional AST import boundaries in `tests/test_architecture_boundaries.py` so `core`, `diagnostics`, and `analytics` never import `gui` or cross-couple.
  - **Strict Non-Human DAU Suppression & Session Accounting (`ForegroundSessionTracker`, `TelemetryBridge`)**: Added `src/gui/controllers/telemetry_bridge.py` to keep `AppController` thin while gating all telemetry and `analytics/installation.json` creation behind active human foreground visibility AND authenticated non-demo (`not is_demo_account`) eligibility. Hidden Windows logon `--autostart`, system-tray background syncs, notification polls, pre-login dialogs, `uthelper_demo`, `web_mode`, and `UTH_TEST_MODE=1` emit `0` events and write `0` identity files. Background pauses `< 30m` resume the same `$session_id`, while `>= 30m` timeouts stamp `uth_session_ended` strictly at `last_foreground_active_utc` to prevent UTC-midnight DAU spillover. Logout and account switches emit `uth_session_ended(account_change)` and wipe/rotate `distinct_id`.
  - **Single-Instance Startup, Shutdown & Consent Wiring (`src/main.py`, `SettingsView`, 12 Allow-Listed Events)**: Wired `load_runtime_public_config` once in `src/main.py` after `bootstrap_windows_instance` wins single-instance ownership (zero duplicate asset reads in `create_default_analytics_runtime`, zero analytics I/O in secondary handoff processes) and guaranteed `< 2ms` spool flush via `analytics_runtime.close()` before `_terminate_embedded_windows_process`. Connected `ANALYTICS_CONSENT` (`enabled` | `disabled`, inheriting `CRASH_REPORTING_CONSENT == "disabled"` on upgrade) in `privacy_section.py` with `SettingsView` callbacks (`apply_analytics_consent` on save and `reset_analytics_state` on the stored-settings Debug `"Reset Settings"` action `_do_reset_settings`, while `_handle_reset_defaults` only edits unsaved form state) plus all 12 allow-listed events across `ViewManager`, `AppController`, `CoursesCoordinator`, `DetailView`, `GradeOverviewView`, `QuizPlayerView`, `CalendarView`, `CoursesTabView`, and `QuizActivityView`.
- **Verification**:
  - `python -m pytest tests extensions/flet_uth_quiz/tests extensions/flet_uth_background_sync/tests -q --tb=short`: **3826 passed, 26 skipped, 0 failed**.
  - `ruff check src tests scripts extensions/flet_uth_quiz/src extensions/flet_uth_quiz/tests extensions/flet_uth_background_sync/src extensions/flet_uth_background_sync/tests`: **All checks passed!**.
  - `python scripts/measure_ui_performance.py`: **All budgets passed** (`detail: wire_kib=9.8 controls=107`, `calendar: wire_kib=140.4 controls=1486`, `grades: wire_kib=3.9 controls=33`, `settings: wire_kib=7.7 controls=68`, `active-host: wire_kib=0.5 controls=2 settings_patch_kib=7.4`).

## PostHog Analytics Audit Remediation — Packaging Verifiers, Config Hardening & Doc Alignment (2026-11-28)

- **Branch & Scope**:
  - `swarm/remediate-ci-docs` — `src/main.py`, `src/diagnostics/release_config.py`, `scripts/{package_unsigned_ipa.py,verify_android_release.py,verify_msix_release.ps1}`, `.github/workflows/{build-ios.yml,release.yml}`, `docs/{PRIVACY.md,adr/0007-privacy-preserving-posthog-analytics.md,guides/store-distribution-submission.md,architecture/refactoring-log.md}`, `tests/{test_diagnostic_release_config.py,test_public_config_packaging.py}`.
- **Changes**:
  - **iOS, Android & MSIX Packaging Verifier Hardening (`VERDICT-M03`, `VERDICT-L05`)**: Added `verify_ios_app_diagnostics_config` and `--verify-app` / `--require-diagnostics-config` to `scripts/package_unsigned_ipa.py` and enabled `--require-diagnostics-config` in `.github/workflows/build-ios.yml` and `.github/workflows/release.yml` while preserving the exact 8-check `release_inventory.py` `.ipa` evidence schema; hardened `scripts/verify_android_release.py:_verify_embedded_diagnostics_config` to iterate `infolist()`, reject duplicate ZIP entries and symlinks, read via `ZipInfo`, and require primary `assets/diagnostics-config.json`; hardened `src/diagnostics/release_config.py` and `scripts/verify_msix_release.ps1` to reject asymmetric Schema v3 PostHog fields, empty `:` / `:0` ports, and special-purpose/transition IPv6 literals (`64:ff9b::/96`, `64:ff9b:1::/48`, `2002::/16`, `2001:0000::/32`, `2001:2::/48`, `100::/64`, `::ffff:0:0/96`, `::ffff:0:0:0/96`), while requiring `app\assets\diagnostics-config.json` under `-RequireDiagnosticsConfig` and `package_format == "msix"` for `-Channel msstore`.
  - **Mobile `_APPDATA_DIR` Fallback & Documentation Alignment (`VERDICT-M08`, `VERDICT-L04`)**: Added `FLET_APP_DATA` fallback after `FLET_APP_STORAGE_DATA` in `src/main.py:_resolve_appdata_dir()`, aligned exact platform storage paths, `"per-process rolling 24h"` rate-cap semantics, and stored-settings Debug `"Reset Settings"` behavior across `docs/PRIVACY.md`, `docs/adr/0007-privacy-preserving-posthog-analytics.md` (`ipa_lts`, zero-event opt-out), and `docs/guides/store-distribution-submission.md` (`--build-environment release --package-format msix` and paired `POSTHOG_*` variables).
- **Verification**:
  - `pytest tests/test_diagnostic_release_config.py tests/test_public_config_packaging.py tests/test_release_hardening.py tests/test_main_single_instance.py -q --tb=short`, `ruff check`, and PowerShell AST parser check (`pwsh` + `powershell.exe`): **All checks passed!**.

## PostHog Cross-Platform Lifecycle, Mobile Sandbox Lock & Privacy Reset Hardening (2026-11-29)

- **Branch & Scope**: `feature/posthog-analytics` — `src/analytics/{_fs_safety,models,runtime,session}.py`, `src/gui/{app_controller,components/settings_view,controllers/telemetry_bridge}.py`, `docs/{TERMS.md,guides/store-distribution-submission.md,releases/2.7.0.md,architecture/refactoring-log.md}`, `tests/{test_analytics_models,test_analytics_session_and_runtime,test_analytics_spool,test_settings_view_state,test_telemetry_bridge_integration}.py`.
- **Changes**:
  - **Desktop `AppLifecycleListener` Isolation & Mobile `app_visible` Guard**: Scoped `TelemetryBridge.install_page_lifecycle_hook(..., is_mobile=bool(platform_utils.IS_MOBILE))` to mobile runtimes so Win32 focus transfers into docked `WindowsWebView2Dock` viewers or adjacent desktop windows never emit false `mobile_background` transitions or preempt `tray_restore`/`window_restore`, removed transient `"inactive"` from `_BACKGROUND_LIFECYCLE_STATES`, and honored `page.app_visible is False` in `AppController._is_window_hidden_or_minimized()` on iOS/Android.
  - **iOS/Android Sandbox Lock Safety & Account-Switch Race Closure**: Skipped POSIX `fcntl.flock` on single-process iOS/Android sandboxes in `exclusive_directory_lock` (preventing iOS `0xdead10cc` termination on background spool flushes and gracefully degrading on `ENOSYS`/`EOPNOTSUPP`/`EPERM` so opt-out purges always unlink local files), invalidated cached `distinct_id` and deferred tracker eligibility across the `identity_store.wipe()` I/O window in `AnalyticsRuntime.set_account_state`, preserved explicit `ANALYTICS_CONSENT` opt-outs across `SettingsView._handle_reset_defaults`, rejected numeric-leading/dotted-hex TLDs in `validate_posthog_host`, and updated `docs/TERMS.md`, `docs/guides/store-distribution-submission.md`, and `docs/releases/2.7.0.md`.
- **Verification**:
  - `ruff check src tests scripts` and full analytics, packaging, settings, release metadata, and telemetry integration suites: **All checks passed!**.

## CH Play Upload Signing Verifier Dependencies (2026-11-29)

- **Branch & Scope**: `ci/fix-chplay-upload-sign-deps` — `.github/workflows/build-android.yml`, `tests/test_public_config_packaging.py`, `docs/architecture/refactoring-log.md`.
- **Changes**:
  - Added `pip install -e .` to the `sign-chplay-upload` job in `.github/workflows/build-android.yml` before invoking `scripts/verify_android_release.py` so `diagnostics.release_config` / `pydantic` runtime validation dependencies are available on the isolated `chplay-upload` runner, locked by a regression assertion in `tests/test_public_config_packaging.py`.
- **Verification**:
  - `pytest tests/test_public_config_packaging.py tests/test_release_hardening.py -q --tb=short` and `ruff check tests/test_public_config_packaging.py`: **All checks passed!**.

## Hotfix 2.7.1: Native MethodChannel Payload Sanitization & Closed-Session Page Update Guards (2026-11-29)

- **Branch & Scope**:
  - `hotfix/2.7.1` (canonical release `2.7.1`, `build_number = 2007001`) — `src/platform_utils/background_sync.py`, `src/gui/app_controller.py`, `extensions/flet_uth_background_sync/flutter/flet_uth_background_sync/{pubspec.yaml,lib/src/service.dart,test/service_test.dart}`, `extensions/flet_uth_background_sync/tests/test_package_contract.py`, `tests/{test_background_sync_bridge,test_demo_gui_guards,test_release_metadata,test_settings_credits_and_version}.py`, `pyproject.toml`, `README.md`, `docs/README.md`, `docs/releases/2.7.1.md`, `docs/architecture/refactoring-log.md`.
- **Root Causes & Changes**:
  - **MethodChannel `DateTime` / Hot-Field Payload Sanitization (`UTHELPER-1A`, `UTHELPER-1B`, `UTHELPER-19`, `UTHELPER-16`)**: `build_refresh_dataset` and `build_prefetched_dataset` inject `_deadline_dt: datetime(...)`, `_title_lower`, and `_course_lower` onto activity dicts, and detail caches carry `details.open_time: datetime(...)` alongside large `description_html` strings. Forwarding those dicts over Flet `invoke_method` caused MsgPack to decode `datetime` as Dart `DateTime`, which Flutter's `StandardMessageCodec` on `MethodChannel('com.uthelper/background_sync')` rejected with `Invalid argument: Instance of 'DateTime'`. Added non-mutating `sanitize_method_channel_payload(...)` in `src/platform_utils/background_sync.py` (preserving primitives, converting `bytearray`/`memoryview` to `bytes` and non-finite `float` `NaN`/`±Inf` to `None`, breaking cyclic references while preserving shared DAG nodes, ISO-encoding `datetime`/`date`/`time`, unwrapping `Enum`/`BaseModel`, stripping `_`-prefixed keys and `description_html` on `import_activities`, and sanitizing `configure` + `schedule_class_sessions`), wrapped `mobile_bridge.import_activities` inside `AppController._reconcile_activity_schedules_for_snapshot` so transient teardown/session-close errors log a warning instead of firing `_unhandled_error_reporter`, and added defense-in-depth `_normalizeForMethodChannel` in `UthBackgroundSyncService` (`service.dart`, preserving underscore keys for secret-vault RPCs and handling non-finite `double` + container cycles).
  - **Destroyed-Session `Page.update()` / `Page.session` Guards (`UTHELPER-1C`)**: Added `_is_closed_session_runtime_error` and `AppController._safe_page_update()` (suppressing closed-session/loop `RuntimeError`s while re-raising unrelated `RuntimeError`s, without pre-checking `hasattr(page, "session")` so unit-test doubles remain compatible), wired `_refresh_ui`, `_render_cards_only`, `_perform_data_sync` (including `finally:` and post-commit updates), `_initialize_android_background`, `_apply_update_event`, `_animate_desktop_filter_open`, and countdown view updates through `self._safe_page_update()`, and guarded `_safe_run_task` / `_run_page_task` against closed-session `RuntimeError`.
- **Verification**:
  - Strict TDD (`RED` -> `GREEN`) verified on `tests/test_background_sync_bridge.py`, `tests/test_demo_gui_guards.py`, `extensions/flet_uth_background_sync/tests/test_package_contract.py`, and Flutter `test/service_test.dart`.
  - `ruff check src tests scripts extensions/flet_uth_quiz/src extensions/flet_uth_quiz/tests extensions/flet_uth_background_sync/src extensions/flet_uth_background_sync/tests`: **All checks passed!**.
  - `flutter analyze --no-pub` & `flutter test --no-pub` (`flet_uth_background_sync`): **0 issues, all tests passed**.
  - Full `pytest` suite (`tests`, `extensions/flet_uth_quiz/tests`, `extensions/flet_uth_background_sync/tests`): **All passed (0 failed)**.

## Flutter bridge diagnostic frames (2026-12-01)

- **Scope**: `src/diagnostics/{redaction,runtime,transport}.py`, `tests/test_diagnostic_runtime.py`, and `docs/PRIVACY.md`.
- The Windows bridge retained sanitized Dart symbols locally, then discarded the caller symbols when building the Sentry report. The report now preserves a fixed allow-list of Dart and Flet frames in caller-to-fault order. Issue grouping remains compatible with existing reports. Bridge records from an earlier run no longer inherit the importing run's screen, action, or breadcrumbs.
- **Verification**: The bridge-to-envelope regression failed on the release baseline with a missing stack trace and confirmed the incorrect startup attribution. After the change, the focused diagnostics and calendar suites passed and Ruff reported no violations.
- The existing calendar shift-color test now freezes the calendar date to the fixture week. This keeps the real return-to-today navigation behavior and makes the assertions independent of the CI run date.

## Active semester grades without transcript results (2026-12-02)

- **Scope**: `AcademicGradeService`, `AppController._show_grades`, academic radar calculations, and regression tests.
- Moved active-semester registration loading and daily caching into `AcademicGradeService`; an empty registration response no longer creates a blank semester, and repeated grade-tab opens reuse the same-day transcript and registration cache.
- Tightened semester and course identity matching to use Portal semester parsing, Vietnamese `đ` normalization, exact codes, and only numeric two-digit class-group suffixes. Authentication failures clear the Portal session and continue to propagate to the login flow.
- An active semester with registered courses but no grades now reports that grades are unavailable instead of claiming stable performance. Overall semester count excludes semesters with no recorded grade data.
- **Verification**: academic radar service/calculator/overall suites plus controller/remediation regressions: 141 passed; `ruff check src tests`: all checks passed. The full-suite attempt stops at unrelated `tests/e2e_courses/test_tier1_office_reader.py::test_f8_tier_a_and_pdf_tier_b_dark_light_toggle` (expected `eval_js` call missing); none of the changed files are in that failure.

## Active semester review follow-up (2026-12-02)

- Preserve separate lecture/lab courses when they share a display name but have conflicting known codes; only use name matching if at least one side has no stable course code.
- When Portal returns an active registration list but no transcript grades, retain those registrations while falling back to Moodle grades in the same active semester. A transient registration refresh failure now preserves the last cached registration list and records that the daily request was attempted.
- **Verification**: 145 academic radar/controller/remediation tests passed; `ruff check src tests` passed. Added service and `_show_grades()` regressions for conflicting course codes, Moodle fallback with active registrations (both live and cached), and stale registration preservation after a network failure.
- A further review pass keeps registered courses visible when Moodle returns no grades or has no user ID, and parses Moodle `shortname` metadata into a class code so its grade merges with the Portal registration while retaining Portal credits.
- **Additional verification**: 150 academic radar/controller/remediation tests passed; `ruff check src tests` passed, including empty-Moodle, missing-user-ID, and Portal/Moodle class-code merge cases.
- Moodle grade results now remain grouped by their parsed term; only the term matching the active Portal registration receives its fallback grade, independent of Moodle result ordering. Old-term-only data remains visible under its original term while the active registration stays ungraded.
- **Additional verification**: service and controller suites passed (116 tests); `ruff check src tests` passed, including both Moodle term orders and old-term-only fallback.

## Dual-Site Non-WS Moodle Turbo Web Engine (Moodle 4.3 & 4.5 `edly`) (2026-12-03)

- **Branch & Scope**:
  - `fix/moodle-web-session-turbo` (Tasks 1–12; ADR 0008):
    - **Pure DI Protocol Core (`src/core/moodle/`, ADR 0006)**: `src/core/moodle/{__init__,ports,capability_gate,keepalive_handler,session_store,web_sync_adapter,web_course_provider,submission_web_gateway,quiz_overview_parser}.py`, `src/core/{client,moodle_service,data_orchestrator,activity_status,course_grade_scraper,course_grades_service,grade_monitor,quiz_entry,maintenance,submission_models,sync_coordinator,data_cache,today_schedule,notification_types}.py`, `src/core/courses/{activity_service,cache_store,catalog_service,models,providers,shortname_parser}.py`, `src/core/use_cases/submission_workflow.py`, `src/config.py`.
    - **Dual-Site UI, State Bus & Complete Account Wipe**: `src/gui/controllers/{state_sync_bus,courses_coordinator,refresh_coordinator}.py`, `src/gui/app_controller.py`, `src/gui/components/{activity_card,calendar_view,detail_view,login_dialog,quiz_player_view,settings_view}.py`, `src/gui/components/courses/{activity_views,courses_tab_view,grade_rows}.py`, `src/gui/components/detail/{submission_presenter,submitted_files_table}.py`, `src/gui/core/utils.py`, `src/gui/view_models/courses_state.py`, `src/notifiers/windows.py`, `src/platform_utils/background_sync.py`.
    - **Mobile Stage A & Quiz Extension Hygiene**: `extensions/flet_uth_background_sync/` (`MoodleWsClient.kt`, `MoodleSyncWorker.kt`, `UthBackgroundSyncPlugin.kt`, `ForegroundActivityImporter.kt`, `SettingsStore.kt`, `NotificationPolicy.kt`, `UthBackgroundSyncPlugin.swift`, `background_sync.py`) and `extensions/flet_uth_quiz/` (`quiz_profile_storage.dart`, `quiz_session_cleaner.dart`, `quiz_player.py`).
    - **DemoSandbox 4.3/4.5 Parity, ADR 0008 & Archive**: `src/core/demo/{moodle_router,moodle_html}.py`, `docs/adr/0008-dual-site-non-ws-web-engine.md`, archived design & plan under `docs/archive/{designs,implementation-plans}/2026-12-03-dual-site-turbo-web-engine*.md`, and regression suites (`tests/test_moodle_*.py`, `tests/test_activity_state_bus_and_wipe.py`, `tests/test_submission_ui_dual_site.py`, `tests/test_demo_service_seams.py`, `tests/test_submission_race_condition.py`).
- **Changes**:
  - **Transport, Auth & Circuit Breaker (Tasks 1–2)**: Built stdlib `KeepAliveHTTPSHandler` with Cloudflare-compatible HTTP/1.1 TLS reuse (`_create_https_context(11)` preserving `post_handshake_auth=True` + ALPN `['http/1.1']`) and 7-condition connection poison guards (strictly retrying only idempotent GET/HEAD and allow-listed read AJAX batches), `WsCapabilityGate` per-origin circuit breaker with zero-auth `tool_mobile_get_public_config` recovery, encrypted per-origin `MoodleSessionStore`, SingleFlight HTML login with quiz-player session leases, and gzip-batched `/lib/ajax/service.php` RPCs.
  - **Unified Dual-Site Sync & Mobile Stage A (Tasks 3–4)**: Implemented `MoodleWebSyncAdapter` (Tier-1 single gzip batch + Tier-2 `core_course_get_updates_since` delta pruning, skipping Moodle 4.5 `/mod/quiz/index.php` PHP `TypeError`), session-cookie `/pluginfile.php` downloads stripping `token=`, and Stage A mobile `foreground_snapshot` alarm preservation + HTTP 403 WS fail-fast (retaining `429`/`408` retryability).
  - **Zero-Data-Loss Dual-Site Submissions (Tasks 5–7)**: Added `O(64 KiB)` FD-pinned `_MultipartStreamReader`, `post_session_form_no_redirect` (`HTTP 303` vs `HTTP 200` validation detection), `WebSubmissionGateway` (authoritative `editsubmission` context, `.previousattempts` exclusion, missing `td.submissionstatusnew` handling, `onlinetext` preservation, two-phase statement consent), and enabled native submission UI on both `courses.ut.edu.vn` and `thnn.ut.edu.vn` with streaming progress and cancel guards.
  - **Dual 4.3/4.5 Quiz, Courses & Gradebook Parsers (Tasks 8–10)**: Added `quiz_overview_parser.py` (Moodle 4.5 newest-first `list_of_attempts` cards + Moodle 4.3 `"Làm lại"` / POST review forms), `MoodleWebCourseProvider` (`mod_subsection` recursive flattening, `coursedisplay=1`, `#region-main` `mod_label` / completion enrichment, `&forceview=1`, THNN HKIII matching), dual-version `course_grade_scraper.py` (`div.courseitem` + `table#overview-grade`), dual-site `GradeMonitor` migration, and Portal JWT log redaction.
  - **UI Freshness, Complete Wipe & DemoSandbox Parity (Tasks 11–12)**: Added `ActivityStateBus` for cross-tab state sync, offloaded heavy I/O from the UI thread, updated `late_allowed` copy, enforced complete cross-site session/cache/storage wipe on logout/account switch, aligned `DemoSandbox` (`moodle_router.py`, `moodle_html.py`) with dual-origin AJAX batches (`limit=0`) and realistic 4.3/4.5 HTML while keeping all write paths fail-closed (`DEMO_READ_ONLY` / `demo_read_only`), added ADR 0008, and archived planning docs into `docs/archive/`.
- **Verification**:
  - `python -m pytest tests extensions/flet_uth_quiz/tests extensions/flet_uth_background_sync/tests -q --tb=short` (isolated `APPDATA`): **4142 passed, 26 skipped, 0 failed**.
  - `ruff check src tests extensions/flet_uth_quiz/src extensions/flet_uth_quiz/tests extensions/flet_uth_background_sync/src extensions/flet_uth_background_sync/tests`: **All checks passed!**.
  - Live read-only 50-request Cloudflare Keep-Alive soak test across `courses.ut.edu.vn` (25) & `thnn.ut.edu.vn` (25) mixing gzip `POST /lib/ajax/service-nologin.php` and `GET /login/index.php`: **50/50 HTTP 200, 0 HTTP 403s, 2 TCP/TLS handshakes (1 per host) in 10.06s**.
- **Follow-up — Assignment & Quiz Metadata Card Deduplication (`DetailView` / `PaneAssignmentView`) (2026-12-03)**:
  - **Files**: `src/core/activity_status.py`, `src/core/moodle/submission_web_gateway.py`, `src/core/moodle/web_sync_adapter.py`, `src/core/data_orchestrator.py`, `src/gui/components/detail_view.py`, `tests/test_moodle_web_submission_gateway.py`, `tests/test_submission_ui_dual_site.py`.
  - **Root Causes & Fixes**: Canonicalized EN/VI submission-status keys (`Submission status` / `Trạng thái bài nộp` -> `Trạng thái nộp bài`) and excluded `.submissionstatustable` file-list, online-text, and comment widgets from `status_data` (both header and structural checks) while keeping `prefetched_snapshot.remote_files` intact; excluded `.activity-dates` deadline/close rows (`Due` / `Closed` / `Đến hạn` / `Đóng lúc`) from `status_data` since `_info_box` already displays `Thời hạn` / `Mở từ`; added semantic alias-group deduplication in `DataOrchestrator._merge_status_data`; updated `DetailView.update_detail` with defense-in-depth case-insensitive skip & row deduplication (so pre-fix caches render cleanly too), prevented `prefetched_snapshot` clobbering, fixed VI unsubmitted (`Không có bài nộp`) coloring via `normalize_submission_status` (plus `C.WARNING` for draft/reopened), suppressed duplicate quiz `KẾT QUẢ` + `Điểm` rows, and safely formatted unambiguous EN/ISO `Last modified` timestamps without swapping `DD/MM/YYYY`.
  - **Verification**: Targeted + extended regression suites (isolated `APPDATA`): **361 passed, 0 failed**; `ruff check src tests`: **All checks passed!**.
- **Follow-up — Duplicate Today Schedule Card & Reusable-Subtree Remount Guard (`ViewManager` / `AppController` / `PaneAssignmentView` / `SettingsView`) (2026-12-03)**:
  - **Files**: `src/gui/core/flet_diff_guard.py`, `src/gui/view_manager.py`, `src/gui/app_controller.py`, `src/gui/components/courses/activity_views.py`, `src/gui/components/settings_view.py`, `tests/test_view_manager_overlays.py`.
  - **Root Causes & Fixes**: Reproduced Flet 0.86.x `DiffBuilder._compare_dataclasses` double-processing `Prop`-backed dataclass fields (`AnimatedSwitcher.content` / `Container.content`): after emitting `Replace content = target` with the full live subtree, Flet immediately re-inserted `target` into `prev_classes` and re-diffed `target` in place against stale `__prev_lists` from before `target` was detached (e.g. resizing wide <-> narrow or refreshing Dashboard cards while on Courses/Calendar/Settings/Grades), emitting duplicate `Add 0 today_schedule_panel` ops on top of `Replace` (rendering two identical `"Hôm nay không có lịch học"` cards) or out-of-range `Remove` ops on shrink. Added `reset_flet_subtree_diff_state` + `set_switcher_content` in `src/gui/core/flet_diff_guard.py` (resetting stale snapshots only when Flutter currently holds a different control in `switcher`), wired it into `ViewManager` (`tab_switcher`, `detail_switcher`, after pre-display mutations), `PaneAssignmentView._body_switcher`, and `SettingsView._view_switcher`, and made `AppController._with_inline_schedule` strictly idempotent and mutually exclusive with wide-mode sidebar.
  - **Verification**: 19 dashboard, schedule, ViewManager, rail, courses, settings, architecture-boundary, and repository-governance suites (isolated `APPDATA`): **316 passed, 0 failed**; `ruff check src tests`: **All checks passed!**.

# Kịch bản báo cáo tiến độ T-KGAT

## Phần 1. Quy trình và giải nghĩa

Pipeline gồm A0 profiling interaction, A1 chọn temporal window, A2 khai thác Freebase độc lập với window, và A3 tích hợp để tạo dataset cuối.

- **Profiling interaction:** thống kê số dòng, users, user-item pairs và phân phối thời gian.
- **Provenance:** thông tin giúp truy vết và tái lập nguồn, ví dụ URL, revision và SHA-256.
- **MID:** mã định danh entity trong Freebase, dùng để nối item Last-FM với entity Freebase.
- **Temporal window:** khoảng thời gian interaction được chọn để xây dataset cho model.

## Phần 2. Nguồn dữ liệu

A0 dùng interaction member trong archive Last-FM trên Google Drive. A2 dùng mapping item-MID từ archive `lastfm-links-recbole` và Freebase RDF dump trên Hugging Face. Revision và SHA-256 được ghi theo protocol.

## Phần 3. Báo cáo A0

A0 đã quét toàn bộ interaction raw file, gồm hơn 1,088 tỷ dòng hợp lệ, 120,322 users và gần 320 triệu user-item pairs. A0 ghi nhận 210,638,025 timestamp khác nhau, từ 1970-01-01 đến 2033-04-21 theo UTC, đồng thời xuất thống kê theo ngày, user periods, phân phối timestamp và manifest. Đây chỉ là khoảng quan sát trong raw file, chưa phải temporal window đã chọn. Tổng thời gian khoảng 3 giờ 35 phút. A0 chưa chọn window và chưa xuất interaction dataset.

## Phần 4. Báo cáo A2: rules và tiến độ

A2 dùng toàn bộ 1,254,923 mapping item-MID, giữ 9 relations KGAT và tối đa 2 semantic hops. CVT chỉ được đi qua khi schema xác nhận; notable_types được giữ terminal. Timestamp chỉ gán khi có bằng chứng đúng relation, chuẩn hóa UTC Unix; thiếu bằng chứng thì giữ NULL và không dùng ngày sinh/ngày nghề nghiệp làm fallback.

### Rules gán timestamp

Với `recording_release`, lấy ngày release của đúng release. Với artist, engineer, producer, song và featured artist, ưu tiên ngày thu âm của recording, sau đó ngày release sớm nhất. `notable_types` luôn NULL. `canonical_version` và `single.versions` chỉ nhận timestamp khi có bằng chứng của chính relation; không dùng proxy yếu. Ngày được chuẩn hóa theo UTC Unix, giữ raw date và precision; mọi assignment lưu source, semantics, rule ID và evidence.

Về tiến độ, pass 0 đã hoàn tất và pass 1 đang tiếp tục từ `full_s8_fixed5`. Đã xử lý hơn 4,796 tỷ RDF rows, đến offset khoảng 226 GB. Session paused do giới hạn output/file Kaggle. Timestamp assignment chưa bắt đầu; tổng thời gian A2 tích lũy hiện khoảng 55 giờ 3 phút qua nhiều session.

### Giải nghĩa

- **CVT là gì?** CVT là viết tắt của *Compound Value Type*, tức node trung gian gom các thuộc tính của cùng một sự kiện. Ví dụ: `Recording A → CVT_1`, rồi `CVT_1 → Artist B` và `CVT_1 → ngày 2010`; như vậy `CVT_1` biểu diễn sự kiện Recording A được Artist B biểu diễn vào năm 2010.
- **Các relations là gì?**
  - `common.topic.notable_types`: loại hoặc nhóm đáng chú ý của entity.
  - `music.recording.releases`: recording xuất hiện trong hoặc thuộc về một release.
  - `music.recording.artist`: artist biểu diễn recording.
  - `music.recording.engineer`: engineer tham gia quá trình recording.
  - `music.recording.producer`: producer tham gia sản xuất recording.
  - `music.recording.canonical_version`: phiên bản chuẩn/canonical của recording.
  - `music.recording.song`: recording liên kết với song hoặc composition.
  - `music.single.versions`: single liên kết với các phiên bản của nó.
  - `music.recording.featured_artists`: các artist khách mời xuất hiện trong recording.
- **Các pass làm gì?**
  - **Pass 0:** tìm facts trực tiếp từ các MID trong mapping.
  - **Pass 1:** xử lý các entity/CVT phát hiện từ pass 0.
  - **Pass tiếp theo:** hoàn thiện hop hoặc evidence còn thiếu nếu vẫn còn requests.
  - **Kết thúc scan:** khi `requests` rỗng, code chuyển sang `assign`.
- **Ví dụ:** pass 0 tìm `Recording A → CVT_1`; pass 1 lấy thêm `CVT_1 → Artist B` và ngày của sự kiện.
- **DuckDB là gì?** Đây là cơ sở dữ liệu nhúng chạy ngay trong Python, dùng để lưu và truy vấn tạm các bảng RDF, `requests` và `done`, không cần server database riêng.
- **Sau khi hết pass thì làm gì?** Khi `requests` rỗng, phase `scan` kết thúc. Code chuyển sang `assign` và gán timestamp từ các triple/evidence đã lưu trong staging; phase này không quét lại toàn bộ `freebase-rdf-latest.gz`.

## Phần 5. Các bước tiếp theo

Em sẽ resume từ checkpoint mới nhất, hoàn tất scan, chuyển sang assign để gán timestamp và thống kê theo relation. Sau đó A1 chọn window, rồi A3 tích hợp interaction dataset với KG để tạo `KG_t1`, `KG_t2` và dataset cuối.

## Kết luận

A0 đã hoàn tất. A2 đang được thực hiện bằng checkpoint/resume để tránh mất hoặc đếm trùng dữ liệu. A1 và A3 chưa bắt đầu.

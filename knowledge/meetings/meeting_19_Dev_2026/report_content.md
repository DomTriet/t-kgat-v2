# Báo cáo tiến độ luận văn T-KGAT

## Phần 1. Quy trình A0–A3

- **A0:** profiling interaction raw file và lưu provenance.
- **A1:** chọn temporal window và materialize interaction dataset.
- **A2:** extract Freebase và gán timestamp, độc lập interaction window.
- **A3:** tích hợp A1 với A2, tạo `KG_t1`, `KG_t2` và dataset cuối.

## Phần 2. Nguồn dữ liệu

- A0: [data-last-fm.zip trên Google Drive](https://drive.google.com/file/d/1uJv74KwX3e0w7azRlfW80kfwbHGt1ZXh/view), member `lfm1b-tracks.inter`.
- A2 mapping: [lastfm-links-recbole.zip trên Google Drive](https://drive.google.com/file/d/1SqoD1_3VgqjrsOo4TJfoR_AeKe_jHl6x/view), member `item_links.tsv`.
- A2 Freebase: [Freebase RDF dump trên Hugging Face](https://huggingface.co/datasets/alex999819/freebase), snapshot `2015-08-09`.
- Revision và SHA-256 được xác minh theo `knowledge/protocol.md`.

## Phần 3. Báo cáo A0

- A0 đã quét toàn bộ interaction raw file bằng streaming.
- `1,088,161,692` dòng hợp lệ; `120,322` users; `319,951,294` user-item pairs.
- Interaction member: `29,426,017,045` bytes.
- `210,638,025` timestamp khác nhau; timestamp từ `36` (**1970-01-01 00:00:36 UTC**) đến `1,997,728,387` (**2033-04-21 20:33:07 UTC**).
- Đây là khoảng timestamp quan sát được trong raw file, chưa phải temporal window và chưa phải khoảng hợp lệ cuối cùng để A1 sử dụng.
- Xuất `daily_stats.csv`, `user_periods.csv`, `timestamp_counts.parquet` và `manifest.json`.
- Tổng thời gian: `12,882.6` giây, khoảng **3 giờ 35 phút**; peak RSS khoảng **4.75 GB**.
- A0 cung cấp thông tin cho A1, chưa chọn window và chưa xuất lại interaction dataset.

## Phần 4. Báo cáo A2: rules và tiến độ

### Rules Freebase

- Dùng toàn bộ `1,254,923` mapping item → MID, độc lập interaction window.
- Giữ 9 relations KGAT gốc và tối đa 2 semantic hops theo cả hai chiều.
- Chỉ đi qua CVT khi schema xác nhận; giữ RDF triples, node CVT, from/to và provenance.
- `notable_types` là terminal, không mở rộng qua node type chung.
- Ưu tiên ngày trực tiếp đúng relation; không fallback ngày sinh/ngày nghề nghiệp.
- Timestamp UTC Unix; ngày thiếu giờ dùng `23:59:59 UTC`; thiếu bằng chứng thì giữ `NULL`.
- Lưu raw date, `date_source`, `date_semantics`, `rule_id`, `precision` và evidence triples.
- A2 chưa temporal cutoff; fact không ngày vẫn được giữ.

### Rules gán timestamp theo relation

- `common.topic.notable_types`: luôn `NULL`.
- `music.recording.releases`: ngày release của đúng release ở đuôi relation; không có thì `NULL`.
- `music.recording.artist`: ngày thu âm của recording → ngày release sớm nhất của recording → `NULL`.
- `music.recording.engineer`: ngày thu âm của recording → ngày release sớm nhất → `NULL`.
- `music.recording.producer`: ngày thu âm của recording → ngày release sớm nhất → `NULL`.
- `music.recording.canonical_version`: chỉ gán khi có bằng chứng thời gian của chính relation; nếu không thì `NULL`.
- `music.recording.song`: ngày thu âm của recording → ngày release sớm nhất → `NULL`; không dùng ngày hoàn thành composition.
- `music.single.versions`: chỉ gán khi có bằng chứng thời gian của chính relation; nếu không thì `NULL`.
- `music.recording.featured_artists`: ngày thu âm của recording → ngày release sớm nhất → `NULL`.

Ngày chỉ có năm dùng ngày cuối năm; chỉ có năm-tháng dùng ngày cuối tháng; ngày đầy đủ giữ nguyên; nhiều ngày cùng ngữ nghĩa lấy ngày sớm nhất. Timestamp dùng UTC Unix, ngày không có giờ dùng `23:59:59 UTC`. Mỗi assignment lưu raw date, precision, `date_source`, `date_semantics`, `rule_id` và evidence triples.

### Tiến độ hiện tại

- Pass 0 đã hoàn tất; pass 1 đang tiếp tục từ `full_s8_fixed5`.
- Đã xử lý `4,796,753,066` RDF rows, đến offset `226,388,128,317`.
- Trạng thái `paused` do giới hạn output/file Kaggle.
- `invalid_utf8 = 0`, `invalid_rdf = 139`, peak RSS khoảng `7.86 GB`.
- Tổng thời gian A2 tích lũy đến checkpoint này: `198,153.6` giây, khoảng **55 giờ 3 phút**.
- Timestamp assignment chưa bắt đầu; chưa có thống kê dated/undated theo relation.

## Phần 5. Các bước tiếp theo

1. Resume từ `full_s8_fixed5` và hoàn tất scan.
2. Chuyển sang `assign` để gán timestamp và xuất thống kê relation.
3. Thực hiện A1 để chọn temporal window và xuất interaction dataset.
4. Thực hiện A3 để tích hợp và tạo dataset cuối.

**Kết luận:** A0 hoàn tất; A2 đang chạy; A1 và A3 chưa thực hiện.

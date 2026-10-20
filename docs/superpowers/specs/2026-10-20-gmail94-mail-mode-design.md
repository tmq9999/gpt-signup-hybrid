# Thiết kế tích hợp mail mode Gmail94 (API)

**Ngày:** 2026-10-20  
**Trạng thái:** Đã thống nhất thiết kế, chờ người dùng duyệt tài liệu trước khi lập implementation plan

## 1. Bối cảnh

GSH hiện có mail mode `gmail_advanced`, nhận URL CheckMail theo từng dòng. Gmail94 là một nguồn email/OTP khác, có SDK Python riêng tại repository `Gmail94` và cơ chế tính phí theo từng order.

Tích hợp mới phải là một mode độc lập để không thay đổi hành vi của `gmail_advanced`. Người dùng nhập số lượng email cần tạo, còn ứng dụng mua từng email đúng lúc một worker thực sự bắt đầu chạy.

## 2. Mục tiêu

- Thêm mail mode `gmail94`, hiển thị là `Gmail94 (API)`.
- Giữ nguyên toàn bộ hành vi của `gmail_advanced` và các mail mode hiện có.
- Cho phép nhập, lưu và kiểm tra Gmail94 API key trong tab Settings.
- API key được hiển thị dạng plaintext theo yêu cầu của công cụ nội bộ.
- Với Gmail94, màn hình Reg nhận số lượng email/job cần tạo thay vì danh sách combo.
- Kiểm tra tài khoản, dịch vụ ChatGPT, giá và số dư trước khi tạo job.
- Mua email sau khi job chiếm được worker slot nhưng trước mọi thao tác proxy, browser hoặc Pure Request tới ChatGPT.
- Lưu order bền vững để retry/restart không mua lại email.
- Dùng trực tiếp async Python SDK trong repository `Gmail94`, không sao chép lại HTTP protocol của Gmail94 vào GSH.

## 3. Ngoài phạm vi

- Không thay thế hoặc đổi tên `gmail_advanced`.
- Không thay đổi thuật toán đăng ký ChatGPT ngoài điểm cấp email và đọc OTP.
- Không tự động hoàn tiền/hủy order Gmail94.
- Không che API key trong giao diện Settings; yêu cầu bảo mật chỉ áp dụng cho log, exception và telemetry.
- Không cam kết giữ chỗ số dư Gmail94 cho toàn bộ hàng đợi vì API hiện tại không có cơ chế reservation.

## 4. Quyết định kiến trúc

### 4.1. Mode và adapter

Đăng ký thêm một `MailModeSpec`:

- ID: `gmail94`
- Label: `Gmail94 (API)`
- Service slug cố định: `chatgpt`
- Input ở màn hình Reg: `gmail94_count`, số nguyên từ 1 đến 200

GSH có một lớp adapter/gateway mỏng bao quanh SDK `gmail94.Gmail94Client`. Adapter chịu trách nhiệm:

- tạo client từ API key trong Settings;
- lấy profile/tài khoản và số dư;
- lấy danh sách service và tìm service `chatgpt`;
- tạo OTP order;
- đọc/chờ OTP theo `order_id`;
- chuẩn hóa exception SDK thành lỗi nghiệp vụ mà UI và job manager hiểu được.

Adapter không tự triển khai endpoint HTTP, chữ ký request hay retry policy của Gmail94. Những chi tiết đó tiếp tục thuộc SDK Gmail94.

### 4.2. Nguồn cấu hình

Settings Store là nguồn dữ liệu duy nhất cho API key, dùng key:

```text
mail_mode.gmail94_api_key
```

Key này phải được thêm chính xác vào whitelist và validator của Settings Store. Giá trị được lưu và trả về nguyên văn để trường Settings có thể hiển thị plaintext. API key không được đưa chủ động vào log, thông báo lỗi, tên job hoặc payload SSE.

### 4.3. API backend

Thêm các endpoint chuyên biệt:

```text
GET  /api/gmail94/config
POST /api/gmail94/config
POST /api/gmail94/test
```

Hợp đồng:

- `GET /api/gmail94/config` trả API key hiện tại dưới dạng plaintext và trạng thái `configured`.
- `POST /api/gmail94/config` kiểm tra kiểu dữ liệu, trim khoảng trắng ngoài, lưu nguyên giá trị còn lại vào Settings Store.
- `POST /api/gmail94/test` chỉ gọi API profile và services; tuyệt đối không tạo order. Kết quả chuẩn hóa gồm trạng thái kết nối, định danh tài khoản nếu SDK cung cấp, số dư, trạng thái service `chatgpt` và giá hiện tại.

Mở rộng `POST /api/jobs`:

- Với các mode cũ, giữ hợp đồng `combos` hiện tại.
- Với `gmail94`, nhận `gmail94_count` và bỏ qua `combos`.
- Backend luôn kiểm tra lại `gmail94_count` là số nguyên trong khoảng 1–200; không chỉ dựa vào validation phía trình duyệt.

### 4.4. Preflight khi bấm Run

Trước khi tạo bất kỳ job Gmail94 nào, backend thực hiện preflight theo thứ tự:

1. Đọc API key từ Settings Store và từ chối nếu trống.
2. Gọi profile để xác thực key/tài khoản và lấy số dư hiện tại.
3. Gọi services, tìm service có slug chính xác `chatgpt` và xác nhận service đang mua được.
4. Lấy giá hiện tại từ response; không hardcode giá.
5. Tính số worker cần được cover:

   ```text
   workers_to_cover = min(gmail94_count, selected_concurrency)
   required_balance = service_price * workers_to_cover
   ```

6. So sánh tiền bằng `Decimal`, không dùng số thực nhị phân.
7. Nếu số dư không đủ, trả lỗi có `balance`, `service_price`, `workers_to_cover` và `required_balance`; không tạo job.
8. Nếu preflight thành công, tạo các placeholder job ở trạng thái queued; chưa mua email.

Preflight chỉ chứng minh số dư đủ cho wave worker hiện tại tại thời điểm kiểm tra. Nó không thể đảm bảo các job còn lại sẽ mua được nếu số dư bị tiêu ở nơi khác hoặc giá thay đổi sau đó.

## 5. Vòng đời job và thứ tự mua email

### 5.1. Trạng thái logic

```text
QUEUED_UNPURCHASED
    -> PURCHASING_EMAIL
    -> EMAIL_READY
    -> REGISTRATION_RUNNING
    -> DONE | FAILED | CANCELLED
```

Các trạng thái logic có thể ánh xạ lên status hiện có và message/progress chi tiết; không bắt buộc thêm toàn bộ giá trị trên thành enum database nếu status hiện tại đã biểu diễn được.

### 5.2. Thứ tự bắt buộc trong worker

Khi một placeholder job thực sự chiếm được worker slot:

1. Nạp lại job mới nhất từ SQLite.
2. Nếu job đã có `mail_order_id`, không mua lại; dùng email/order đã lưu.
3. Nếu chưa có order, gọi `create_otp_order(service="chatgpt")` đúng một lần.
4. Xác thực response có cả `email` hợp lệ và `order_id` không rỗng.
5. Ghi atomically `email`, `mail_order_id` và `mail_service` vào SQLite.
6. Chỉ sau khi transaction lưu thành công mới chọn proxy, mở browser hoặc bắt đầu Pure Request/ChatGPT flow.

Điểm bất biến quan trọng:

```text
Không có email + order_id đã lưu => không được bắt đầu bất kỳ ChatGPT flow nào.
```

Nếu SDK trả về thành công nhưng ghi SQLite thất bại, job dừng ngay, giữ lỗi cùng `order_id` không nhạy cảm để hỗ trợ phục hồi thủ công; không tự mua lại order khác.

Nếu database có `mail_order_id` nhưng thiếu email, coi đó là dữ liệu cần phục hồi thủ công; không được suy diễn rằng chưa mua và không được tạo order mới.

Giao dịch với API Gmail94 và transaction SQLite không thể là một distributed transaction. Vì vậy vẫn có một cửa sổ lỗi rất nhỏ nếu process chết sau khi Gmail94 đã tạo order nhưng trước khi SQLite commit. Trong trường hợp này hệ thống ưu tiên tránh trừ tiền lần hai: job không tự retry mua, ghi nhận lỗi mua mơ hồ khi có thể và yêu cầu đối soát/phục hồi thủ công.

### 5.3. Retry, restart và hủy

- `create_otp_order` không được retry tự động, kể cả lỗi timeout/network mơ hồ, vì server có thể đã trừ tiền dù client chưa nhận response.
- Các lệnh idempotent như profile, services và đọc OTP có thể dùng retry policy sẵn có của SDK.
- Retry/restart job đã có `mail_order_id` phải dùng lại order đó và tiếp tục đọc OTP từ cùng order.
- Retry job chưa có `mail_order_id` được phép mua lần đầu khi worker chạy lại.
- Hủy job còn queued và chưa mua email không phát sinh chi phí.
- Hủy sau khi đã mua giữ nguyên email/order trong database để có thể retry sau này.
- Nếu mua không trả về email hoặc order ID hợp lệ, job chuyển failed và không mở browser, không chọn proxy, không gửi request ChatGPT.

## 6. Mô hình dữ liệu và phục hồi

Mở rộng bảng `jobs` bằng hai cột nullable:

```text
mail_order_id TEXT NULL
mail_service  TEXT NULL
```

Trường `email` hiện có được cập nhật từ định danh placeholder sang email thật sau khi mua. Mỗi placeholder cần một định danh nội bộ duy nhất để tránh bị logic dedupe theo email loại bỏ trước khi có email thật.

Mọi đường đọc/ghi job phải mang theo hai trường mới, gồm:

- tạo job;
- lấy job đơn/lấy danh sách;
- cập nhật sau khi mua;
- retry;
- phục hồi job sau khi backend restart;
- SSE/API serialization nếu giao diện cần hiển thị trạng thái order.

Migration phải tương thích database hiện có: kiểm tra schema và chỉ `ALTER TABLE` khi cột chưa tồn tại.

## 7. Tích hợp OTP vào signup flow

Sau khi email/order đã được lưu, request đăng ký nhận email thật như các mode khác. Factory mail provider tạo Gmail94 provider với `order_id` đã lưu.

Provider dùng SDK để poll OTP với cấu hình từ GSH:

- timeout mặc định: 300 giây;
- poll interval mặc định: 5 giây.

Cả Browser flow và Pure Request flow phải nhận cùng email đã mua. Gmail94 provider chỉ chịu trách nhiệm lấy OTP; việc mua order nằm ở job manager trước khi signup flow bắt đầu để bảo đảm thứ tự mua → persist → chạy.

## 8. Thiết kế giao diện

### 8.1. Settings

Thêm mục `Gmail94` trong sidebar Settings, gồm:

- ô `API Key` kiểu text thường, hiển thị đầy đủ;
- nút `Save`;
- nút `Test API`;
- vùng kết quả test: kết nối, tài khoản, số dư, trạng thái service ChatGPT và giá hiện tại.

Nút Test API không tạo order và không làm thay đổi số dư.

### 8.2. Reg

Khi chọn `Gmail94 (API)`:

- ẩn textarea combo;
- hiển thị trường `Số lượng email cần tạo`;
- chỉ nhận số nguyên 1–200;
- giữ nguyên bộ chọn Single/Multi hiện tại làm concurrency;
- hiển thị mô tả rằng email được mua khi worker bắt đầu và số dư preflight chỉ cover wave hiện tại.

Khi chuyển lại mode cũ, khôi phục textarea và hành vi cũ, không làm mất nội dung người dùng đã nhập trong phiên giao diện.

Trong danh sách Jobs, placeholder ban đầu hiển thị `Gmail94 slot N`; sau khi mua thành công, UI cập nhật sang email thật qua cơ chế refresh/SSE hiện có.

## 9. Dependency và cài đặt

GSH dùng Gmail94 SDK dưới dạng editable local dependency.

Quy tắc tìm SDK:

1. Nếu có biến môi trường `GMAIL94_SDK_PATH`, dùng đường dẫn tuyệt đối từ biến này.
2. Nếu không có, tìm repository sibling theo layout workspace chuẩn.
3. Xác nhận thư mục có `pyproject.toml` của package `gmail94` trước khi cài.
4. Cài bằng Python/venv của GSH ở editable mode.
5. Nếu không tìm thấy hoặc import thất bại, setup/run phải dừng với lỗi rõ ràng nêu đường dẫn đã kiểm tra và cách đặt `GMAIL94_SDK_PATH`.

Không copy source SDK vào repository GSH và không hardcode đường dẫn máy cá nhân trong code.

## 10. An toàn và quan sát

- API key được hiển thị plaintext trong Settings theo yêu cầu, nhưng không được log.
- Lỗi từ SDK phải được làm sạch trước khi trả về UI nếu có khả năng chứa header/token.
- Log vòng đời job được phép chứa job ID, service, email đã mua và order ID; không chứa API key.
- Log phải cho thấy các mốc `preflight`, `purchasing`, `email persisted`, `registration started` để kiểm tra thứ tự vận hành.
- Mọi response lỗi mua email phải phân biệt được lỗi xác thực, không đủ số dư, service không khả dụng, response thiếu dữ liệu và lỗi network mơ hồ.

## 11. Kiểm thử bắt buộc

### 11.1. Settings và preflight

- Save/load API key giữ đúng plaintext.
- Test API chỉ gọi profile/services và không gọi create order.
- Thiếu/sai API key bị từ chối trước khi tạo job.
- Không có service `chatgpt` hoặc service không khả dụng bị từ chối trước khi tạo job.
- Tính số dư bằng `price × min(count, concurrency)` với `Decimal`.
- Số dư thiếu bị từ chối và database không có placeholder job mới.

### 11.2. Job lifecycle

- UI và backend cùng từ chối count ngoài 1–200 hoặc không phải số nguyên.
- Sau preflight, placeholder được tạo nhưng chưa có order.
- Thứ tự gọi được xác nhận: mua → persist → bắt đầu signup.
- Response mua thiếu email/order ID làm job failed và không có proxy/browser/ChatGPT request.
- Lỗi ghi database sau khi mua không bắt đầu signup và không mua lại.
- Lỗi network mơ hồ từ create order không kích hoạt retry create order.
- Retry/restart với order đã lưu không tạo order mới.
- Retry job chưa từng có order được mua lần đầu.
- Hủy queued job không gọi create order.

### 11.3. Signup và OTP

- Browser flow nhận đúng email Gmail94 đã mua.
- Pure Request flow nhận đúng email Gmail94 đã mua.
- Provider đọc OTP theo đúng `order_id` đã lưu.
- Timeout/poll interval sử dụng cấu hình GSH 300 giây/5 giây.

### 11.4. Tương thích và setup

- Các mail mode hiện có, đặc biệt `gmail_advanced`, không đổi hành vi.
- Database cũ được migrate idempotently.
- Setup tìm được sibling SDK hoặc đường dẫn từ `GMAIL94_SDK_PATH`.
- Thiếu SDK tạo lỗi hướng dẫn rõ ràng thay vì lỗi import khó hiểu.

## 12. Tiêu chí chấp nhận

Tích hợp được xem là hoàn thành khi:

1. Người dùng lưu/test được API key plaintext trong Settings mà không phát sinh order.
2. Chọn Gmail94, nhập count và bấm Run sẽ chạy preflight trước khi tạo job.
3. Mỗi worker chỉ mua email ngay trước lần chạy đầu tiên của job và chỉ bắt đầu signup sau khi email/order đã được lưu.
4. Mọi retry/restart đều tái sử dụng order đã lưu, không phát sinh mua trùng.
5. Browser và Pure Request đều đăng ký bằng email Gmail94 và đọc OTP qua SDK.
6. Test tự động bao phủ các trường hợp lỗi tài chính, lỗi mua mơ hồ, persistence, retry/restart và tương thích mode cũ.


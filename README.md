# Lãi Kép

Trang web theo dõi cổ phiếu, ETF, trái phiếu và vàng bằng dữ liệu thật, mô phỏng đầu tư định kỳ (DCA) và lập kế hoạch tự do tài chính. Dùng được trên máy tính và điện thoại; trên iPhone có thể thêm vào Màn hình chính để mở như một ứng dụng.

Trang chạy hoàn toàn trên GitHub Pages, không cần máy chủ hay tài khoản trả phí nào.

## Cấu trúc

| Đường dẫn | Nội dung |
| --- | --- |
| `site/index.html` | Toàn bộ giao diện và phần tính toán (HTML, CSS, JavaScript trong một tệp) |
| `site/data/market.json` | Dữ liệu thị trường đã tính sẵn, được trang tải khi mở |
| `site/manifest.webmanifest`, `site/icons/` | Tên, biểu tượng khi thêm vào màn hình chính |
| `updater/update_market.py` | Script lấy giá từ Yahoo Finance và tính các chỉ số (chỉ dùng thư viện chuẩn của Python) |
| `.github/workflows/pages.yml` | Tự chạy script mỗi ngày và đăng lại trang |

## Tự động cập nhật

GitHub Actions chạy `pages.yml` lúc 16:30 giờ Việt Nam từ thứ Hai đến thứ Bảy: lấy dữ liệu mới, lưu `site/data/market.json` vào kho rồi đăng lại trang. Muốn cập nhật ngay, vào tab **Actions**, chọn **Cập nhật dữ liệu và đăng trang**, bấm **Run workflow**.

Nếu Yahoo tạm từ chối truy cập, script giữ dữ liệu của lần trước cho mã bị lỗi và trang vẫn được đăng.

## Chạy thử trên máy

```bash
python3 updater/update_market.py --out site/data/market.json
python3 -m http.server 8765 --directory site
```

Rồi mở http://localhost:8765.

## Dùng khi không có mạng

Trang có service worker (`site/sw.js`): mỗi lần mở khi có mạng, trang và số liệu mới nhất được lưu lại; khi mất mạng, ứng dụng trên màn hình chính vẫn mở được bằng bản đã lưu. Nếu số liệu cũ hơn khoảng 3,5 ngày, trang hiện cảnh báo ở đầu.

## Hiệu ứng 3D

Đồng xu xoay, thẻ nghiêng theo chuột và "Tháp lãi kép" đều dựng bằng CSS, không dùng thư viện 3D hay WebGL để tiết kiệm bộ nhớ. Đồng xu tạm dừng khi khuất màn hình. Máy có ít bộ nhớ hoặc ít nhân, và máy bật "giảm chuyển động", sẽ hiển thị bản đứng yên.

## Dữ liệu cá nhân

Kế hoạch, số tài sản và nhật ký đầu tư chỉ lưu trong trình duyệt của từng máy, không được gửi lên kho này. Để chuyển sang máy khác, dùng mục **Chuyển kế hoạch sang máy khác** trong trang Kế hoạch.

## Lưu ý

Thông tin chỉ nhằm mục đích tham khảo và giáo dục tài chính, không phải lời khuyên mua bán chứng khoán. Kết quả quá khứ không bảo đảm kết quả tương lai.

Nguồn Yahoo Finance không có lịch sử VN-Index và thiếu giá ETF VN30 (E1VFVN30) từ cuối 2022 đến hết 2024; các tháng thiếu được ước tính theo diễn biến các cổ phiếu lớn và được ghi chú trên trang.

import cv2
import pyzbar.pyzbar as pyzbar

# ESP32-CAM 실시간 스트림 주소
# 카메라 live stream IP 주소를 아래에 입력
url = "http://172.20.10.3:81/stream"

# 스트림 연결
cap = cv2.VideoCapture(url)

font = cv2.FONT_HERSHEY_PLAIN
prev = ""

if not cap.isOpened():
    print("카메라 스트림 연결 실패")
    print("IP 주소와 스트림 포트를 확인하세요.")
    exit()

cv2.namedWindow("live transmission", cv2.WINDOW_AUTOSIZE)

while True:
    ret, frame = cap.read()

    if not ret:
        print("영상 프레임을 가져오지 못했습니다.")
        break

    # QR 코드 인식
    decodedObjects = pyzbar.decode(frame)

    for obj in decodedObjects:
        data = obj.data.decode("utf-8", errors="replace")

        if data != prev:
            print("Type:", obj.type)
            print("Data:", data)
            prev = data

        # QR 코드 내용 화면에 표시
        cv2.putText(
            frame,
            data,
            (50, 50),
            font,
            2,
            (255, 0, 0),
            3
        )

    cv2.imshow("live transmission", frame)

    # ESC 키를 누르면 종료
    if cv2.waitKey(1) == 27:
        break

cap.release()
cv2.destroyAllWindows()

홍채 인증 MPC - 사용법
======================

홍채 벡터 두 개(등록용, 인증용)를 넣으면 같은 사람인지 판정해 줍니다.
판정은 서버 A, B, C가 값을 나눠 가진 채로 계산합니다(MPC).


■ 바로 해보기

1. main.py 더블클릭
2. 창이 하나씩 열림 → 처음 창에 next 입력하면 다음 단계
3. 마지막 창에 PASS(같은 사람) 또는 FAIL(다른 사람)이 나옴
4. 창 닫기: exit 입력

지금 들어 있는 EYE_ENROLL.bin, EYE_AUTHENTICATION.bin은 예시 파일입니다.
같은 사람 사진 두 장으로 만든 거라 PASS가 나옵니다.


■ 내 벡터로 바꾸기

AI로 만든 벡터 파일을 아래 이름으로 바꿔서 main 폴더에 넣으면 끝입니다.

  등록용 → EYE_ENROLL.bin
  인증용 → EYE_AUTHENTICATION.bin

AI 결과 폴더(embedding.int8.bin + metadata.json)를 통째로
EYE_ENROLL, EYE_AUTHENTICATION 이라는 폴더 이름으로 넣어도 됩니다.
이렇게 하면 등록·인증이 같은 모델로 만든 건지도 확인해 줍니다.

다시 처음부터 등록하고 싶으면 IrisMPC_main_data 폴더를 지우세요.


■ 바이너리 안을 보고 싶을 때

EYE_ENROLL.view.json 을 메모장으로 열면 128개 숫자가 다 보입니다.
(실행할 때마다 자동으로 다시 만들어짐)

예시 EYE_ENROLL.bin 의 실제 모습:

  49 4d 50 43 ...  ← "IMPC" 파일 표시와 정보 (ID, 크기 등)
  09 f8 09 00 0b ... ← 실제 값: 9, -8, 9, 0, 11, ...
  마지막 32바이트   ← 파일이 바뀌었는지 확인하는 값


■ 폴더 안에 뭐가 있나

  main.py              프로그램
  EYE_*.bin            입력 벡터 (예시)
  EYE_*.view.json      위 파일 확인용
  AI\                  AI 코드 (GitHub)
  예시_원본\            예시를 만든 사진
  IrisMPC_main_data\   등록 정보 (자동 생성, 공유 금지)


■ 알아둘 것

- 연구용이라 화면에 키와 비밀값이 다 나옵니다. 외부에 공유하지 마세요.
- 서버 A, B, C는 실제로는 한 컴퓨터 안에서 돌아갑니다.

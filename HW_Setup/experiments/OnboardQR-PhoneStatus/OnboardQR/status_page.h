#pragma once

static const char statusPage[] = R"PAGE(<!doctype html>
<html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>QR 인식 확인</title>
<style>body{font:18px system-ui;margin:24px;line-height:1.5}pre{font:inherit;white-space:pre-wrap;overflow-wrap:anywhere}</style>
<h1>QR 인식 확인</h1><pre id="status">보드에 연결 중…</pre>
<a href="/snapshot.jpg">카메라 사진 보기</a>
<script>
async function update() {
  const output = document.getElementById('status');
  try {
    const response = await fetch('/status', {cache:'no-store'});
    if (!response.ok) throw Error();
    output.textContent = await response.text();
  } catch { output.textContent = '보드 응답 대기 중. ESP32-QR 연결을 확인하세요.'; }
  setTimeout(update, 1000);
}
update();
</script></html>)PAGE";

#pragma once
static const char resultPage[] = R"PAGE(
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>QR 스캐너</title><h1>QR 스캐너</h1><pre style="white-space:pre-wrap;overflow-wrap:anywhere" id="result"></pre>
<script>
async function refresh() {
  try {
    const r = await fetch('/result', {cache:'no-store'});
    document.getElementById('result').textContent = await r.text();
  } catch { document.getElementById('result').textContent = '연결 확인 중'; }
  setTimeout(refresh, 500);
}
refresh();
</script>)PAGE";

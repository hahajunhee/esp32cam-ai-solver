# Anthropic API 키를 이 PC 의 사용자 환경변수에 저장한다. 키는 화면에 보이지 않고 파일에도 남지 않는다.
$ErrorActionPreference = "Stop"
$name = "ANTHROPIC_API_KEY"
Write-Host "Anthropic API 키를 붙여 넣고(마우스 오른쪽 클릭) Enter 를 누르세요."
Write-Host "입력하는 글자는 화면에 * 로 보입니다."
Write-Host ""

$saved = [Environment]::GetEnvironmentVariable($name, "User")
$state = if ($saved) { "저장돼 있음. 유지하려면 Enter" } else { "없음" }
$secure = Read-Host -AsSecureString "$name [$state]"
$value = (New-Object System.Net.NetworkCredential("", $secure)).Password.Trim().Trim('"')
if ($value) {
  if ($value.Length -lt 20 -or $value -match "\s") {
    Write-Host "  -> 키 형식이 아닌 것 같아 저장하지 않았습니다 (길이 $($value.Length))." -ForegroundColor Yellow
  } else {
    [Environment]::SetEnvironmentVariable($name, $value, "User")
    Write-Host "  -> 저장했습니다." -ForegroundColor Green
  }
}

$ok = [bool][Environment]::GetEnvironmentVariable($name, "User")
Write-Host ""
Write-Host "현재 상태: $(if ($ok) { '저장됨' } else { '없음' })"
Write-Host "이제 '실행.bat' 창을 닫고 다시 실행하세요."

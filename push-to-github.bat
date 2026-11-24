@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================================
echo  把「社媒选品」仓库推送到 GitHub
echo  仓库：github.com/spider-man333/社媒选品   （Private）
echo ============================================================
echo.

where gh >nul 2>&1
if errorlevel 1 (
  echo [!] 没有找到 GitHub CLI ^(gh^)。
  echo     请先安装并登录，任选一种：
  echo       1^) winget install --id GitHub.cli   然后 gh auth login
  echo       2^) 双击 %TEMP%\claude\ghcli\gh.msi  然后 gh auth login
  echo.
  echo     如果不想装 gh，也可以用下面的手动方式：
  echo       - 在 https://github.com/new 新建 Private 仓库，名字填 社媒选品
  echo       - 然后在本目录执行：
  echo           git remote add origin https://github.com/spider-man333/社媒选品.git
  echo           git push -u origin main
  echo.
  pause
  exit /b 1
)

echo [1/3] 检查登录状态...
gh auth status >nul 2>&1
if errorlevel 1 (
  echo     尚未登录，即将打开授权流程：
  gh auth login --hostname github.com --git-protocol https --web
  if errorlevel 1 goto fail
)

echo [2/3] 创建 Private 仓库并设置 origin（已存在则跳过）...
gh repo view spider-man333/社媒选品 >nul 2>&1
if errorlevel 1 (
  gh repo create spider-man333/社媒选品 --private --source . --remote origin --description "社媒需求发现 → 亚马逊选品 → 市场验证 → 供应链与运营计划 的本地工具链"
  if errorlevel 1 goto fail
) else (
  echo     仓库已存在，直接推送。
  git remote get-url origin >nul 2>&1 || git remote add origin https://github.com/spider-man333/社媒选品.git
)

echo [3/3] 推送 main 分支...
git push -u origin main
if errorlevel 1 goto fail

echo.
echo ============================================================
echo  完成：https://github.com/spider-man333/社媒选品
echo ============================================================
pause
exit /b 0

:fail
echo.
echo [x] 出错了。把上面的错误信息发给 Claude 即可。
pause
exit /b 1

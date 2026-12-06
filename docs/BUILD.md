# Сборка

Веб-режим: Python 3.11+, `start.bat` или `sh start.sh`. Для Desktop установите Python и WebView2 Runtime. В корне можно запустить `python -m pip install -r requirements-desktop.txt`, затем `python desktop.py` на Windows.

## Windows EXE

Собирается из `launcher-src/` (Go, Python, clang при пересборке ресурсов). В Linux/WSL из этого каталога: `GOOS=windows GOARCH=amd64 CGO_ENABLED=0 GO111MODULE=off go build -trimpath -ldflags="-s -w -H windowsgui" -o ../Para.exe .` Ресурс иконки уже включён в `.syso`. Скрипт `patch_resources.py` корректирует PE-ресурс; см. `launcher-src/BUILD.txt` для исходной структуры каталогов (при иной структуре скорректируйте пути скрипта). EXE кладётся рядом с `server.py` и `desktop.py`. В Git хранится исходный код, а не скомпилированный EXE.

## Проверки

`python -m compileall server.py desktop.py planner_store.py sdo.py` проверяет синтаксис. Проверки авторизации, СДО, недельного расписания и синхронизации нужно провести на Windows и реальном аккаунте. Не считать тестовые данные подтверждением работоспособности университетских интеграций.
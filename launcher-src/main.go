package main

import (
	"crypto/sha256"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"unsafe"
)

var user32 = syscall.NewLazyDLL("user32.dll")
var kernel32 = syscall.NewLazyDLL("kernel32.dll")
var messageBox = user32.NewProc("MessageBoxW")
var createMutex = kernel32.NewProc("CreateMutexW")
var closeHandle = kernel32.NewProc("CloseHandle")
var allocConsole = kernel32.NewProc("AllocConsole")
var freeConsole = kernel32.NewProc("FreeConsole")

func msg(text string, flags uintptr) uintptr {
	t, _ := syscall.UTF16PtrFromString(text)
	title, _ := syscall.UTF16PtrFromString("Пара — учебный планер")
	r, _, _ := messageBox.Call(0, uintptr(unsafe.Pointer(t)), uintptr(unsafe.Pointer(title)), flags)
	return r
}
func fail(s string)           { msg(s, 0x10) }
func exists(path string) bool { _, e := os.Stat(path); return e == nil }
func console(base, name string, args ...string) error {
	cmd := exec.Command(name, args...)
	cmd.Dir = base
	// A console is attached only during first-time setup. Keep a log as well.
	out, err := os.OpenFile("CONOUT$", os.O_WRONLY, 0)
	if err == nil {
		defer out.Close()
		cmd.Stdout = out
		cmd.Stderr = out
	} else {
		f, e := os.OpenFile(filepath.Join(base, "desktop-install.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0600)
		if e != nil {
			return e
		}
		defer f.Close()
		cmd.Stdout = f
		cmd.Stderr = f
	}
	return cmd.Run()
}
func shortcut(base, exe string) {
	// Resolve the actual Desktop known folder (including OneDrive) through WScript.
	// Paths are environment variables, not interpolated into PowerShell source.
	script := `$ErrorActionPreference='Stop'; $w=New-Object -ComObject WScript.Shell; $d=[Environment]::GetFolderPath('DesktopDirectory'); $p=Join-Path $d 'Пара.lnk'; if (!(Test-Path -LiteralPath $p)) {$s=$w.CreateShortcut($p); $s.TargetPath=$env:PARA_EXE; $s.WorkingDirectory=$env:PARA_HOME; $s.IconLocation=$env:PARA_EXE+',0'; $s.Description='Пара - учебный планер'; $s.Save()}`
	cmd := exec.Command("powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script)
	cmd.Env = append(os.Environ(), "PARA_EXE="+exe, "PARA_HOME="+base)
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	_ = cmd.Run()
}
func main() {
	exe, err := os.Executable()
	if err != nil {
		fail(err.Error())
		return
	}
	base := filepath.Dir(exe)
	if !exists(filepath.Join(base, "desktop.py")) || !exists(filepath.Join(base, "server.py")) {
		fail("Распакуй архив целиком в папку приложения. Para.exe нельзя запускать отдельно от остальных файлов.")
		return
	}
	mutexName, _ := syscall.UTF16PtrFromString("Local\\MireaParaDesktop8765")
	h, _, e := createMutex.Call(0, 0, uintptr(unsafe.Pointer(mutexName)))
	if h == 0 {
		fail("Не удалось создать блокировку запуска: " + e.Error())
		return
	}
	defer closeHandle.Call(h)
	if e == syscall.Errno(183) {
		msg("«Пара» уже запущена. Найди её окно на панели задач.", 0x40)
		return
	}
	py := filepath.Join(base, ".venv", "Scripts", "python.exe")
	req, er := os.ReadFile(filepath.Join(base, "requirements.txt"))
	if er != nil {
		fail(er.Error())
		return
	}
	desk, er := os.ReadFile(filepath.Join(base, "requirements-desktop.txt"))
	if er != nil {
		fail(er.Error())
		return
	}
	stamp := fmt.Sprintf("%x", sha256.Sum256(append(req, desk...)))
	marker := filepath.Join(base, ".venv", "para-desktop-ready.txt")
	old, _ := os.ReadFile(marker)
	if !exists(py) || string(old) != stamp {
		if msg("Первый запуск: нужно один раз установить компоненты приложения. Откроется окно установки; затем «Пара» запустится сама. Продолжить?", 0x41) != 1 {
			return
		}
		allocConsole.Call()
		defer freeConsole.Call()
		if !exists(py) {
			if console(base, "py", "-3", "-m", "venv", ".venv") != nil {
				if console(base, "python", "-m", "venv", ".venv") != nil {
					fail("Установи Python 3.11–3.13 (64-bit) и запусти Para.exe снова.")
					return
				}
			}
		}
		if err := console(base, py, "-m", "pip", "install", "-r", "requirements-desktop.txt"); err != nil {
			fail("Установка компонентов не завершилась. Проверь интернет и Python, затем повтори запуск.\n" + err.Error())
			return
		}
		if err := os.WriteFile(marker, []byte(stamp), 0600); err != nil {
			fail(err.Error())
			return
		}
		freeConsole.Call()
	}
	shortcut(base, exe)
	log, err := os.OpenFile(filepath.Join(base, "desktop.log"), os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0600)
	if err != nil {
		fail(err.Error())
		return
	}
	defer log.Close()
	cmd := exec.Command(py, "-u", "desktop.py")
	cmd.Dir = base
	cmd.Stdout = log
	cmd.Stderr = log
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	if err := cmd.Run(); err != nil {
		fail("Приложение завершилось с ошибкой. Подробности в desktop.log рядом с Para.exe.\n" + err.Error())
	}
}

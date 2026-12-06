//go:build windows

package main

import (
	"bufio"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"syscall"
)

const enableEchoInput = 0x0004

var (
	kernel32           = syscall.NewLazyDLL("kernel32.dll")
	procSetConsoleMode = kernel32.NewProc("SetConsoleMode")
	stdinReader        = bufio.NewReader(os.Stdin)
)

func readSecretLine(prompt string) (string, error) {
	fmt.Fprint(os.Stderr, prompt)
	handle := syscall.Handle(os.Stdin.Fd())
	var oldMode uint32
	echoDisabled := false
	if err := syscall.GetConsoleMode(handle, &oldMode); err == nil {
		result, _, _ := procSetConsoleMode.Call(uintptr(handle), uintptr(oldMode&^enableEchoInput))
		if result == 0 {
			return "", fmt.Errorf("无法关闭控制台回显，已停止读取口令")
		}
		echoDisabled = true
	}
	if echoDisabled {
		defer procSetConsoleMode.Call(uintptr(handle), uintptr(oldMode))
	}
	line, err := stdinReader.ReadString('\n')
	fmt.Fprintln(os.Stderr)
	if err != nil {
		if !errors.Is(err, io.EOF) || line == "" {
			return "", err
		}
	}
	return strings.TrimRight(line, "\r\n"), nil
}

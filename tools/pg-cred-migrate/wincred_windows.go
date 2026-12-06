//go:build windows

package main

import (
	"encoding/binary"
	"fmt"
	"runtime"
	"syscall"
	"unicode/utf16"
	"unsafe"
)

var (
	advapi32       = syscall.NewLazyDLL("advapi32.dll")
	procCredReadW  = advapi32.NewProc("CredReadW")
	procCredWriteW = advapi32.NewProc("CredWriteW")
	procCredFree   = advapi32.NewProc("CredFree")
)

type credentialW struct {
	Flags              uint32
	Type               uint32
	TargetName         *uint16
	Comment            *uint16
	LastWritten        syscall.Filetime
	CredentialBlobSize uint32
	CredentialBlob     *byte
	Persist            uint32
	AttributeCount     uint32
	Attributes         uintptr
	TargetAlias        *uint16
	UserName           *uint16
}

type windowsCredentialStore struct{}

func win32CallError(operation string, callErr error) error {
	if errno, ok := callErr.(syscall.Errno); ok {
		return fmt.Errorf("%s failed (win32 error %d)", operation, uintptr(errno))
	}
	return fmt.Errorf("%s failed", operation)
}

func isNotFoundError(callErr error) bool {
	errno, ok := callErr.(syscall.Errno)
	return ok && uintptr(errno) == win32ErrorNotFound
}

func freeCredential(cred *credentialW) {
	_, _, _ = procCredFree.Call(uintptr(unsafe.Pointer(cred)))
}

func utf16PtrToString(ptr *uint16) string {
	if ptr == nil {
		return ""
	}
	length := 0
	for *(*uint16)(unsafe.Add(unsafe.Pointer(ptr), uintptr(length)*2)) != 0 {
		length++
	}
	if length == 0 {
		return ""
	}
	return syscall.UTF16ToString(unsafe.Slice(ptr, length))
}

func decodeUTF16LE(data []byte) (string, error) {
	if len(data)%2 != 0 {
		return "", fmt.Errorf("credential blob has odd byte length")
	}
	if len(data) == 0 {
		return "", nil
	}
	units := make([]uint16, len(data)/2)
	for index := range units {
		units[index] = binary.LittleEndian.Uint16(data[index*2:])
	}
	return string(utf16.Decode(units)), nil
}

func encodeUTF16LE(value string) []byte {
	units := utf16.Encode([]rune(value))
	data := make([]byte, len(units)*2)
	for index, unit := range units {
		binary.LittleEndian.PutUint16(data[index*2:], unit)
	}
	return data
}

func readGenericCredential(target string) (transferCredential, bool, error) {
	targetPtr, err := syscall.UTF16PtrFromString(target)
	if err != nil {
		return transferCredential{}, false, fmt.Errorf("invalid credential target")
	}
	var cred *credentialW
	result, _, callErr := procCredReadW.Call(
		uintptr(unsafe.Pointer(targetPtr)),
		uintptr(credTypeGeneric),
		0,
		uintptr(unsafe.Pointer(&cred)),
	)
	if result == 0 {
		if isNotFoundError(callErr) {
			return transferCredential{}, false, nil
		}
		return transferCredential{}, false, win32CallError("CredReadW", callErr)
	}
	defer freeCredential(cred)
	username := utf16PtrToString(cred.UserName)
	password := ""
	if cred.CredentialBlobSize > 0 {
		if cred.CredentialBlob == nil {
			return transferCredential{}, false, fmt.Errorf("credential blob pointer is empty")
		}
		blob := unsafe.Slice(cred.CredentialBlob, int(cred.CredentialBlobSize))
		password, err = decodeUTF16LE(blob)
		if err != nil {
			return transferCredential{}, false, err
		}
	}
	return transferCredential{Target: target, Username: username, Password: password}, true, nil
}

func writeGenericCredential(target, username, password string) error {
	targetPtr, err := syscall.UTF16PtrFromString(target)
	if err != nil {
		return fmt.Errorf("invalid credential target")
	}
	usernamePtr, err := syscall.UTF16PtrFromString(username)
	if err != nil {
		return fmt.Errorf("invalid credential username")
	}
	blob := encodeUTF16LE(password)
	var blobPtr *byte
	if len(blob) > 0 {
		blobPtr = &blob[0]
	}
	cred := credentialW{
		Type:               credTypeGeneric,
		TargetName:         targetPtr,
		CredentialBlobSize: uint32(len(blob)),
		CredentialBlob:     blobPtr,
		Persist:            credPersistLocalMachine,
		UserName:           usernamePtr,
	}
	result, _, callErr := procCredWriteW.Call(uintptr(unsafe.Pointer(&cred)), 0)
	runtime.KeepAlive(blob)
	runtime.KeepAlive(targetPtr)
	runtime.KeepAlive(usernamePtr)
	if result == 0 {
		return win32CallError("CredWriteW", callErr)
	}
	return nil
}

func genericCredentialExists(target string) (bool, error) {
	targetPtr, err := syscall.UTF16PtrFromString(target)
	if err != nil {
		return false, fmt.Errorf("invalid credential target")
	}
	var cred *credentialW
	result, _, callErr := procCredReadW.Call(
		uintptr(unsafe.Pointer(targetPtr)),
		uintptr(credTypeGeneric),
		0,
		uintptr(unsafe.Pointer(&cred)),
	)
	if result == 0 {
		if isNotFoundError(callErr) {
			return false, nil
		}
		return false, win32CallError("CredReadW", callErr)
	}
	freeCredential(cred)
	return true, nil
}

func (windowsCredentialStore) Read(target string) (transferCredential, bool, error) {
	return readGenericCredential(target)
}

func (windowsCredentialStore) Write(target, username, password string) error {
	return writeGenericCredential(target, username, password)
}

func (windowsCredentialStore) Exists(target string) (bool, error) {
	return genericCredentialExists(target)
}

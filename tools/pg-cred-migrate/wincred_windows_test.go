//go:build windows

package main

import (
	"crypto/rand"
	"encoding/hex"
	"os"
	"syscall"
	"testing"
	"unsafe"
)

var procCredDeleteW = advapi32.NewProc("CredDeleteW")

func deleteGenericCredentialForTest(target string) {
	targetPtr, err := syscall.UTF16PtrFromString(target)
	if err != nil {
		return
	}
	_, _, _ = procCredDeleteW.Call(uintptr(unsafe.Pointer(targetPtr)), uintptr(credTypeGeneric), 0)
}

func TestWindowsCredentialStoreRoundTripSystem(t *testing.T) {
	if os.Getenv("PG_CRED_MIGRATE_SYSTEM_TEST") != "1" {
		t.Skip("set PG_CRED_MIGRATE_SYSTEM_TEST=1 to run the Windows Credential Manager integration test")
	}
	randomBytes := make([]byte, 8)
	if _, err := rand.Read(randomBytes); err != nil {
		t.Fatalf("rand.Read: %v", err)
	}
	target := "devin-token-analytics/test/pg-cred-migrate-" + hex.EncodeToString(randomBytes)
	deleteGenericCredentialForTest(target)
	t.Cleanup(func() { deleteGenericCredentialForTest(target) })

	store := windowsCredentialStore{}
	if err := store.Write(target, "fixture-user", "fixture-password-π"); err != nil {
		t.Fatalf("Write: %v", err)
	}
	exists, err := store.Exists(target)
	if err != nil {
		t.Fatalf("Exists: %v", err)
	}
	if !exists {
		t.Fatalf("credential was not visible after write")
	}
	cred, exists, err := store.Read(target)
	if err != nil {
		t.Fatalf("Read: %v", err)
	}
	if !exists {
		t.Fatalf("credential not found after write")
	}
	if cred.Username != "fixture-user" || cred.Password != "fixture-password-π" {
		t.Fatalf("credential roundtrip mismatch")
	}
}

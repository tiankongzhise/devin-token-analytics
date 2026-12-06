package main

import (
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

const testPassphrase = "test-passphrase-123"

func fixtureCredentials() []transferCredential {
	return []transferCredential{
		{
			Target:   defaultTargets[0],
			Username: "fixture-admin-user",
			Password: "fixture-admin-secret-not-real",
		},
		{
			Target:   defaultTargets[1],
			Username: "fixture-app-user",
			Password: "fixture-app-secret-not-real",
		},
		{
			Target:   defaultTargets[2],
			Username: "fixture-readonly-user",
			Password: "fixture-readonly-secret-not-real",
		},
	}
}

type fakeCredentialStore struct {
	credentials map[string]transferCredential
	existing    map[string]bool
	writes      map[string]transferCredential
}

func newFakeCredentialStore(credentials []transferCredential) *fakeCredentialStore {
	store := &fakeCredentialStore{
		credentials: make(map[string]transferCredential),
		existing:    make(map[string]bool),
		writes:      make(map[string]transferCredential),
	}
	for _, cred := range credentials {
		store.credentials[cred.Target] = cred
	}
	return store
}

func (store *fakeCredentialStore) Read(target string) (transferCredential, bool, error) {
	cred, exists := store.credentials[target]
	return cred, exists, nil
}

func (store *fakeCredentialStore) Write(target, username, password string) error {
	cred := transferCredential{Target: target, Username: username, Password: password}
	store.writes[target] = cred
	store.credentials[target] = cred
	return nil
}

func (store *fakeCredentialStore) Exists(target string) (bool, error) {
	return store.existing[target], nil
}

func TestEncryptDecryptRoundTrip(t *testing.T) {
	credentials := fixtureCredentials()
	pkg, err := encryptCredentials(credentials, testPassphrase)
	if err != nil {
		t.Fatalf("encryptCredentials: %v", err)
	}
	decrypted, err := decryptCredentials(pkg, testPassphrase)
	if err != nil {
		t.Fatalf("decryptCredentials: %v", err)
	}
	if !reflect.DeepEqual(decrypted, credentials) {
		t.Fatalf("roundtrip mismatch")
	}
}

func TestDecryptRejectsWrongPassphrase(t *testing.T) {
	pkg, err := encryptCredentials(fixtureCredentials(), testPassphrase)
	if err != nil {
		t.Fatalf("encryptCredentials: %v", err)
	}
	_, err = decryptCredentials(pkg, testPassphrase+"wrong")
	if err == nil || !strings.Contains(err.Error(), "口令不正确") {
		t.Fatalf("expected wrong-passphrase error, got %v", err)
	}
}

func TestMarkdownContainsIdentifiersButNotSecrets(t *testing.T) {
	credentials := fixtureCredentials()
	path := filepath.Join(t.TempDir(), "transfer.md")
	if err := writeTransferMarkdown(path, credentials, testPassphrase, false); err != nil {
		t.Fatalf("writeTransferMarkdown: %v", err)
	}
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("ReadFile: %v", err)
	}
	text := string(data)
	if !strings.Contains(text, beginMarker) || !strings.Contains(text, endMarker) {
		t.Fatalf("markdown missing transfer markers")
	}
	for _, cred := range credentials {
		if !strings.Contains(text, cred.Target) {
			t.Fatalf("markdown missing target %s", cred.Target)
		}
		if strings.Contains(text, cred.Username) {
			t.Fatalf("markdown contains plaintext username")
		}
		if strings.Contains(text, cred.Password) {
			t.Fatalf("markdown contains plaintext password")
		}
	}
	pkg, err := extractTransferPackage(text)
	if err != nil {
		t.Fatalf("extractTransferPackage: %v", err)
	}
	decrypted, err := decryptCredentials(pkg, testPassphrase)
	if err != nil {
		t.Fatalf("decryptCredentials: %v", err)
	}
	if !reflect.DeepEqual(decrypted, credentials) {
		t.Fatalf("markdown roundtrip mismatch")
	}
}

func TestWriteRefusesExistingOutputUnlessOverwrite(t *testing.T) {
	credentials := fixtureCredentials()
	path := filepath.Join(t.TempDir(), "transfer.md")
	if err := writeTransferMarkdown(path, credentials, testPassphrase, false); err != nil {
		t.Fatalf("writeTransferMarkdown: %v", err)
	}
	if err := writeTransferMarkdown(path, credentials, testPassphrase, false); err == nil {
		t.Fatalf("expected existing-output error")
	}
	if err := writeTransferMarkdown(path, credentials, testPassphrase, true); err != nil {
		t.Fatalf("overwrite writeTransferMarkdown: %v", err)
	}
}

func TestImportWritesMissingAndSkipsExisting(t *testing.T) {
	credentials := fixtureCredentials()
	path := filepath.Join(t.TempDir(), "transfer.md")
	if err := writeTransferMarkdown(path, credentials, testPassphrase, false); err != nil {
		t.Fatalf("writeTransferMarkdown: %v", err)
	}
	store := newFakeCredentialStore(nil)
	store.existing[defaultTargets[1]] = true
	result, err := importCredentials(path, testPassphrase, false, store)
	if err != nil {
		t.Fatalf("importCredentials: %v", err)
	}
	if !reflect.DeepEqual(result.Skipped, []string{defaultTargets[1]}) {
		t.Fatalf("unexpected skipped targets: %#v", result.Skipped)
	}
	if !reflect.DeepEqual(result.Imported, []string{defaultTargets[0], defaultTargets[2]}) {
		t.Fatalf("unexpected imported targets: %#v", result.Imported)
	}
	if _, exists := store.writes[defaultTargets[1]]; exists {
		t.Fatalf("existing target was overwritten without --overwrite")
	}
	for _, index := range []int{0, 2} {
		expected := credentials[index]
		actual := store.writes[expected.Target]
		if actual.Username != expected.Username || actual.Password != expected.Password {
			t.Fatalf("written credential mismatch for %s", expected.Target)
		}
	}
}

func TestImportOverwriteReplacesExistingTargets(t *testing.T) {
	credentials := fixtureCredentials()
	path := filepath.Join(t.TempDir(), "transfer.md")
	if err := writeTransferMarkdown(path, credentials, testPassphrase, false); err != nil {
		t.Fatalf("writeTransferMarkdown: %v", err)
	}
	store := newFakeCredentialStore(nil)
	for _, target := range defaultTargets {
		store.existing[target] = true
	}
	result, err := importCredentials(path, testPassphrase, true, store)
	if err != nil {
		t.Fatalf("importCredentials: %v", err)
	}
	if len(result.Skipped) != 0 {
		t.Fatalf("unexpected skipped targets: %#v", result.Skipped)
	}
	if len(store.writes) != len(defaultTargets) {
		t.Fatalf("expected all targets to be written, got %d", len(store.writes))
	}
}

func TestImportRejectsPartialPackage(t *testing.T) {
	path := filepath.Join(t.TempDir(), "transfer.md")
	if err := writeTransferMarkdown(path, fixtureCredentials()[:1], testPassphrase, false); err != nil {
		t.Fatalf("writeTransferMarkdown: %v", err)
	}
	_, err := importCredentials(path, testPassphrase, false, newFakeCredentialStore(nil))
	if err == nil || !strings.Contains(err.Error(), "三个 PostgreSQL 凭据") {
		t.Fatalf("expected partial-package error, got %v", err)
	}
}

func TestCollectCredentialsErrorDoesNotLeakSecrets(t *testing.T) {
	credentials := fixtureCredentials()
	store := newFakeCredentialStore(credentials)
	delete(store.credentials, defaultTargets[1])
	_, err := collectCredentials(store)
	if err == nil {
		t.Fatalf("expected missing-credential error")
	}
	message := err.Error()
	if !strings.Contains(message, defaultTargets[1]) {
		t.Fatalf("error does not identify missing target")
	}
	for _, cred := range credentials {
		if strings.Contains(message, cred.Username) || strings.Contains(message, cred.Password) {
			t.Fatalf("error leaks credential material")
		}
	}
}

type nonPersistingCredentialStore struct {
	fakeCredentialStore
}

func (store *nonPersistingCredentialStore) Write(target, username, password string) error {
	return nil
}

func TestImportVerifiesWrittenCredential(t *testing.T) {
	credentials := fixtureCredentials()
	path := filepath.Join(t.TempDir(), "transfer.md")
	if err := writeTransferMarkdown(path, credentials, testPassphrase, false); err != nil {
		t.Fatalf("writeTransferMarkdown: %v", err)
	}
	store := &nonPersistingCredentialStore{fakeCredentialStore: *newFakeCredentialStore(nil)}
	_, err := importCredentials(path, testPassphrase, false, store)
	if err == nil || !strings.Contains(err.Error(), "校验 Windows 凭据失败") {
		t.Fatalf("expected verification error, got %v", err)
	}
}

func TestReadPassphraseFromReader(t *testing.T) {
	passphrase, err := readPassphraseFromReader(strings.NewReader(testPassphrase + string(rune(13)) + string(rune(10))))
	if err != nil {
		t.Fatalf("readPassphraseFromReader: %v", err)
	}
	if passphrase != testPassphrase {
		t.Fatalf("passphrase mismatch")
	}
	if _, err := readPassphraseFromReader(strings.NewReader("short" + string(rune(10)))); err == nil {
		t.Fatalf("expected short-passphrase error")
	}
}

func TestCLIHasNoPassphraseValueFlag(t *testing.T) {
	data, err := os.ReadFile("main.go")
	if err != nil {
		t.Fatalf("ReadFile main.go: %v", err)
	}
	text := string(data)
	forbidden := []string{
		`flags.String("passphrase`,
		`flags.String("password`,
		"--password",
	}
	for _, fragment := range forbidden {
		if strings.Contains(text, fragment) {
			t.Fatalf("CLI must not accept secrets as command-line arguments")
		}
	}
}

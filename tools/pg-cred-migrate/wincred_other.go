//go:build !windows

package main

import "errors"

type windowsCredentialStore struct{}

func (windowsCredentialStore) Read(target string) (transferCredential, bool, error) {
	return transferCredential{}, false, errors.New("Windows Credential Manager is only available on Windows")
}

func (windowsCredentialStore) Write(target, username, password string) error {
	return errors.New("Windows Credential Manager is only available on Windows")
}

func (windowsCredentialStore) Exists(target string) (bool, error) {
	return false, errors.New("Windows Credential Manager is only available on Windows")
}

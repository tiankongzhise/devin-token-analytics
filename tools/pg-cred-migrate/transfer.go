package main

import (
	"crypto/aes"
	"crypto/cipher"
	"crypto/pbkdf2"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"
	"unicode/utf8"
)

const (
	transferFormat          = "devin-token-analytics/pg-credential-transfer"
	transferVersion         = 1
	kdfName                 = "PBKDF2-HMAC-SHA256"
	kdfIterations           = 600_000
	maxKDFIterations        = 5_000_000
	cipherName              = "AES-256-GCM"
	saltBytes               = 16
	nonceBytes              = 12
	minPassphraseRunes      = 12
	beginMarker             = "<!-- BEGIN DEVIN-TOKEN-ANALYTICS-PG-CREDENTIAL-TRANSFER -->"
	endMarker               = "<!-- END DEVIN-TOKEN-ANALYTICS-PG-CREDENTIAL-TRANSFER -->"
	transferFilename        = "devin-token-analytics-pg-credentials-transfer.md"
	credTypeGeneric         = 1
	credPersistLocalMachine = 2
	win32ErrorNotFound      = 1168
)

var authenticatedData = []byte("devin-token-analytics/pg-credential-transfer/v1")

var defaultTargets = []string{
	"devin-token-analytics/pgsql/devin_token_analytics/admin",
	"devin-token-analytics/pgsql/devin_token_analytics/app",
	"devin-token-analytics/pgsql/devin_token_analytics/readonly",
}

var targetLabels = map[string]string{
	"devin-token-analytics/pgsql/devin_token_analytics/admin":    "管理员/迁移账号",
	"devin-token-analytics/pgsql/devin_token_analytics/app":      "运行时同步账号",
	"devin-token-analytics/pgsql/devin_token_analytics/readonly": "只读账号",
}

type transferCredential struct {
	Target   string `json:"target"`
	Username string `json:"username"`
	Password string `json:"password"`
}

func (cred transferCredential) String() string {
	return cred.Target + "（用户名和密码已隐藏）"
}

func (cred transferCredential) GoString() string {
	return cred.String()
}

type kdfParams struct {
	Name       string `json:"name"`
	Iterations int    `json:"iterations"`
	Salt       string `json:"salt"`
}

type cipherParams struct {
	Name  string `json:"name"`
	Nonce string `json:"nonce"`
}

type transferPackage struct {
	Format     string       `json:"format"`
	Version    int          `json:"version"`
	CreatedAt  string       `json:"created_at"`
	KDF        kdfParams    `json:"kdf"`
	Cipher     cipherParams `json:"cipher"`
	Ciphertext string       `json:"ciphertext"`
}

type credentialPayload struct {
	Credentials []transferCredential `json:"credentials"`
}

type credentialStore interface {
	Read(target string) (transferCredential, bool, error)
	Write(target, username, password string) error
	Exists(target string) (bool, error)
}

type importResult struct {
	Imported []string
	Skipped  []string
}

func validateNewPassphrase(passphrase string) error {
	if utf8.RuneCountInString(passphrase) < minPassphraseRunes {
		return fmt.Errorf("迁移包口令至少需要 %d 个字符", minPassphraseRunes)
	}
	return nil
}

func encryptCredentials(credentials []transferCredential, passphrase string) (transferPackage, error) {
	if err := validateNewPassphrase(passphrase); err != nil {
		return transferPackage{}, err
	}
	salt := make([]byte, saltBytes)
	if _, err := rand.Read(salt); err != nil {
		return transferPackage{}, fmt.Errorf("生成加密 salt 失败")
	}
	nonce := make([]byte, nonceBytes)
	if _, err := rand.Read(nonce); err != nil {
		return transferPackage{}, fmt.Errorf("生成加密 nonce 失败")
	}
	key, err := pbkdf2.Key(sha256.New, passphrase, salt, kdfIterations, 32)
	if err != nil {
		return transferPackage{}, fmt.Errorf("派生加密密钥失败")
	}
	defer clear(key)
	plaintext, err := json.Marshal(credentialPayload{Credentials: credentials})
	if err != nil {
		return transferPackage{}, fmt.Errorf("序列化凭据迁移负载失败")
	}
	defer clear(plaintext)
	block, err := aes.NewCipher(key)
	if err != nil {
		return transferPackage{}, fmt.Errorf("初始化加密算法失败")
	}
	aead, err := cipher.NewGCM(block)
	if err != nil {
		return transferPackage{}, fmt.Errorf("初始化 AES-GCM 失败")
	}
	ciphertext := aead.Seal(nil, nonce, plaintext, authenticatedData)
	return transferPackage{
		Format:    transferFormat,
		Version:   transferVersion,
		CreatedAt: time.Now().UTC().Format(time.RFC3339),
		KDF: kdfParams{
			Name:       kdfName,
			Iterations: kdfIterations,
			Salt:       base64.StdEncoding.EncodeToString(salt),
		},
		Cipher: cipherParams{
			Name:  cipherName,
			Nonce: base64.StdEncoding.EncodeToString(nonce),
		},
		Ciphertext: base64.StdEncoding.EncodeToString(ciphertext),
	}, nil
}

func decodeBase64Field(value, field string) ([]byte, error) {
	decoded, err := base64.StdEncoding.DecodeString(value)
	if err != nil {
		return nil, fmt.Errorf("迁移包格式无效：%s", field)
	}
	return decoded, nil
}

func decryptCredentials(pkg transferPackage, passphrase string) ([]transferCredential, error) {
	if pkg.Format != transferFormat || pkg.Version != transferVersion {
		return nil, errors.New("迁移包格式或版本不受支持")
	}
	if pkg.KDF.Name != kdfName || pkg.Cipher.Name != cipherName {
		return nil, errors.New("迁移包加密算法不受支持")
	}
	if pkg.KDF.Iterations <= 0 || pkg.KDF.Iterations > maxKDFIterations {
		return nil, errors.New("迁移包格式无效：KDF iterations")
	}
	salt, err := decodeBase64Field(pkg.KDF.Salt, "kdf.salt")
	if err != nil {
		return nil, err
	}
	nonce, err := decodeBase64Field(pkg.Cipher.Nonce, "cipher.nonce")
	if err != nil {
		return nil, err
	}
	ciphertext, err := decodeBase64Field(pkg.Ciphertext, "ciphertext")
	if err != nil {
		return nil, err
	}
	if len(salt) < saltBytes || len(nonce) != nonceBytes || len(ciphertext) == 0 {
		return nil, errors.New("迁移包格式无效：加密参数长度")
	}
	key, err := pbkdf2.Key(sha256.New, passphrase, salt, pkg.KDF.Iterations, 32)
	if err != nil {
		return nil, errors.New("派生解密密钥失败")
	}
	defer clear(key)
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, errors.New("初始化解密算法失败")
	}
	aead, err := cipher.NewGCM(block)
	if err != nil {
		return nil, errors.New("初始化 AES-GCM 失败")
	}
	plaintext, err := aead.Open(nil, nonce, ciphertext, authenticatedData)
	if err != nil {
		return nil, errors.New("迁移包口令不正确或文件已损坏")
	}
	defer clear(plaintext)
	var payload credentialPayload
	if err := json.Unmarshal(plaintext, &payload); err != nil {
		return nil, errors.New("迁移包明文结构无效")
	}
	seen := make(map[string]bool, len(payload.Credentials))
	for _, cred := range payload.Credentials {
		if cred.Target == "" || cred.Username == "" || cred.Password == "" {
			return nil, errors.New("迁移包明文结构无效")
		}
		if seen[cred.Target] {
			return nil, errors.New("迁移包包含重复凭据标识")
		}
		seen[cred.Target] = true
	}
	return payload.Credentials, nil
}

func renderTransferMarkdown(pkg transferPackage, targets []string) (string, error) {
	payloadJSON, err := json.MarshalIndent(pkg, "", "  ")
	if err != nil {
		return "", errors.New("序列化迁移包失败")
	}
	var rows strings.Builder
	for _, target := range targets {
		label := targetLabels[target]
		if label == "" {
			label = "项目凭据"
		}
		fmt.Fprintf(&rows, "| `%s` | %s |\n", target, label)
	}
	var text strings.Builder
	text.WriteString("# devin-token-analytics PostgreSQL 凭据迁移包\n\n")
	fmt.Fprintf(&text, "生成时间（UTC）：`%s`\n\n", pkg.CreatedAt)
	text.WriteString("> 本文件是**加密迁移包**，不包含明文密码。它只用于把三个 PostgreSQL 凭据迁移到第二台 Windows 设备；导入完成并验证后应删除本文件。不要把本文件提交到仓库。\n\n")
	text.WriteString("## 包含的凭据标识\n\n")
	text.WriteString("| Windows 凭据 target | 用途 |\n")
	text.WriteString("|---|---|\n")
	text.WriteString(rows.String())
	text.WriteString("\n## 加密负载\n\n")
	text.WriteString(beginMarker + "\n")
	text.WriteString("```json\n")
	text.Write(payloadJSON)
	text.WriteString("\n```\n")
	text.WriteString(endMarker + "\n\n")
	text.WriteString("## 第二台设备导入\n\n")
	text.WriteString("把本文件、非秘密配置文件和 `pg-cred-migrate.exe` 复制到第二台设备，然后运行：\n\n")
	text.WriteString("```powershell\n")
	text.WriteString(".\\pg-cred-migrate.exe import --input <本文件路径>\n")
	text.WriteString("```\n\n")
	text.WriteString("导入时会交互式询问导出口令；口令不会出现在命令行。若目标凭据已存在，默认跳过；确认要替换时才添加 `--overwrite`。\n")
	return text.String(), nil
}

func extractTransferPackage(markdown string) (transferPackage, error) {
	start := strings.Index(markdown, beginMarker)
	if start < 0 {
		return transferPackage{}, errors.New("未在 Markdown 中找到迁移包加密负载")
	}
	bodyStart := start + len(beginMarker)
	end := strings.Index(markdown[bodyStart:], endMarker)
	if end < 0 {
		return transferPackage{}, errors.New("迁移包加密负载结束标记缺失")
	}
	block := strings.TrimSpace(markdown[bodyStart : bodyStart+end])
	if !strings.HasPrefix(block, "```json") {
		return transferPackage{}, errors.New("迁移包加密负载不是 JSON 代码块")
	}
	block = strings.TrimSpace(strings.TrimPrefix(block, "```json"))
	if !strings.HasSuffix(block, "```") {
		return transferPackage{}, errors.New("迁移包 JSON 代码块未闭合")
	}
	block = strings.TrimSpace(strings.TrimSuffix(block, "```"))
	var pkg transferPackage
	if err := json.Unmarshal([]byte(block), &pkg); err != nil {
		return transferPackage{}, errors.New("迁移包加密负载不是有效 JSON")
	}
	return pkg, nil
}

func writeTransferMarkdown(outputPath string, credentials []transferCredential, passphrase string, overwrite bool) error {
	pkg, err := encryptCredentials(credentials, passphrase)
	if err != nil {
		return err
	}
	targets := make([]string, 0, len(credentials))
	for _, cred := range credentials {
		targets = append(targets, cred.Target)
	}
	text, err := renderTransferMarkdown(pkg, targets)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(outputPath), 0o755); err != nil {
		return fmt.Errorf("创建输出目录失败：%s", filepath.Dir(outputPath))
	}
	flags := os.O_WRONLY | os.O_CREATE
	if overwrite {
		flags |= os.O_TRUNC
	} else {
		flags |= os.O_EXCL
	}
	file, err := os.OpenFile(outputPath, flags, 0o600)
	if err != nil {
		if errors.Is(err, os.ErrExist) {
			return fmt.Errorf("输出文件已存在：%s；确认替换时使用 --overwrite", outputPath)
		}
		return fmt.Errorf("创建迁移包失败：%s", outputPath)
	}
	_, writeErr := file.WriteString(text)
	closeErr := file.Close()
	if writeErr != nil {
		return fmt.Errorf("写入迁移包失败：%s", outputPath)
	}
	if closeErr != nil {
		return fmt.Errorf("关闭迁移包失败：%s", outputPath)
	}
	_ = os.Chmod(outputPath, 0o600)
	return nil
}

func collectCredentials(store credentialStore) ([]transferCredential, error) {
	credentials := make([]transferCredential, 0, len(defaultTargets))
	missing := make([]string, 0)
	invalid := make([]string, 0)
	for _, target := range defaultTargets {
		cred, exists, err := store.Read(target)
		if err != nil {
			return nil, fmt.Errorf("读取 Windows 凭据失败：%s", target)
		}
		if !exists {
			missing = append(missing, target)
			continue
		}
		if cred.Username == "" || cred.Password == "" {
			invalid = append(invalid, target)
			continue
		}
		cred.Target = target
		credentials = append(credentials, cred)
	}
	if len(missing) > 0 || len(invalid) > 0 {
		parts := make([]string, 0, 2)
		if len(missing) > 0 {
			parts = append(parts, "缺少凭据："+strings.Join(missing, "、"))
		}
		if len(invalid) > 0 {
			parts = append(parts, "凭据用户名或密码为空："+strings.Join(invalid, "、"))
		}
		return nil, errors.New(strings.Join(parts, "；"))
	}
	return credentials, nil
}

func exportCredentials(outputPath, passphrase string, overwrite bool, store credentialStore) error {
	credentials, err := collectCredentials(store)
	if err != nil {
		return err
	}
	return writeTransferMarkdown(outputPath, credentials, passphrase, overwrite)
}

func exactProjectCredentials(credentials []transferCredential) ([]transferCredential, error) {
	if len(credentials) != len(defaultTargets) {
		return nil, errors.New("迁移包未精确包含本项目三个 PostgreSQL 凭据标识，已拒绝导入")
	}
	byTarget := make(map[string]transferCredential, len(credentials))
	for _, cred := range credentials {
		if _, exists := byTarget[cred.Target]; exists {
			return nil, errors.New("迁移包包含重复凭据标识")
		}
		byTarget[cred.Target] = cred
	}
	ordered := make([]transferCredential, 0, len(defaultTargets))
	for _, target := range defaultTargets {
		cred, exists := byTarget[target]
		if !exists {
			return nil, errors.New("迁移包未精确包含本项目三个 PostgreSQL 凭据标识，已拒绝导入")
		}
		ordered = append(ordered, cred)
	}
	return ordered, nil
}

func importCredentials(inputPath, passphrase string, overwrite bool, store credentialStore) (importResult, error) {
	result := importResult{
		Imported: make([]string, 0, len(defaultTargets)),
		Skipped:  make([]string, 0, len(defaultTargets)),
	}
	data, err := os.ReadFile(inputPath)
	if err != nil {
		return result, fmt.Errorf("无法读取迁移包：%s", inputPath)
	}
	pkg, err := extractTransferPackage(string(data))
	if err != nil {
		return result, err
	}
	credentials, err := decryptCredentials(pkg, passphrase)
	if err != nil {
		return result, err
	}
	credentials, err = exactProjectCredentials(credentials)
	if err != nil {
		return result, err
	}
	for _, cred := range credentials {
		exists, err := store.Exists(cred.Target)
		if err != nil {
			return result, fmt.Errorf("检查 Windows 凭据失败：%s", cred.Target)
		}
		if exists && !overwrite {
			result.Skipped = append(result.Skipped, cred.Target)
			continue
		}
		if err := store.Write(cred.Target, cred.Username, cred.Password); err != nil {
			return result, fmt.Errorf("写入 Windows 凭据失败：%s", cred.Target)
		}
		written, exists, err := store.Read(cred.Target)
		if err != nil || !exists || written.Username != cred.Username || written.Password != cred.Password {
			return result, fmt.Errorf("校验 Windows 凭据失败：%s", cred.Target)
		}
		result.Imported = append(result.Imported, cred.Target)
	}
	return result, nil
}

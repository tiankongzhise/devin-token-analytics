package main

import (
	"bufio"
	"flag"
	"fmt"
	"io"
	"os"
	"strings"
)

func defaultTransferPath() string {
	return transferFilename
}

func printUsage() {
	fmt.Fprintf(os.Stderr, `pg-cred-migrate：加密迁移本项目的三个 PostgreSQL Windows 凭据

用法：
  pg-cred-migrate export [--output <迁移包.md>] [--overwrite] [--passphrase-stdin]
  pg-cred-migrate import [--input <迁移包.md>] [--overwrite]

默认迁移包路径：
  %s

说明：
  - 默认通过交互式无回显输入读取口令，不提供口令值命令行参数；
  - --passphrase-stdin 仅供本机自动化从 stdin 读取一次口令，口令不得写入命令行/文件/日志；
  - Markdown 迁移包只包含凭据标识和 AES-256-GCM 加密负载，不包含明文密码；
  - import 默认跳过第二台设备已存在的 target，确认替换时才使用 --overwrite。
`, defaultTransferPath())
}

func readPassphraseFromReader(reader io.Reader) (string, error) {
	line, err := bufio.NewReader(io.LimitReader(reader, 4096)).ReadString(10)
	if err != nil && err != io.EOF {
		return "", fmt.Errorf("从 stdin 读取迁移包口令失败: %w", err)
	}
	line = strings.TrimRight(line, string(rune(13))+string(rune(10)))
	if line == "" {
		return "", fmt.Errorf("迁移包口令不能为空")
	}
	if err := validateNewPassphrase(line); err != nil {
		return "", err
	}
	return line, nil
}

func readPassphraseFromStdin() (string, error) {
	return readPassphraseFromReader(os.Stdin)
}

func promptNewPassphrase() (string, error) {
	first, err := readSecretLine("设置迁移包口令（至少 12 个字符，输入不回显）: ")
	if err != nil {
		return "", err
	}
	second, err := readSecretLine("再次输入迁移包口令: ")
	if err != nil {
		return "", err
	}
	if first != second {
		return "", fmt.Errorf("两次输入的迁移包口令不一致")
	}
	if err := validateNewPassphrase(first); err != nil {
		return "", err
	}
	return first, nil
}

func promptExistingPassphrase() (string, error) {
	passphrase, err := readSecretLine("输入迁移包口令（输入不回显）: ")
	if err != nil {
		return "", err
	}
	if passphrase == "" {
		return "", fmt.Errorf("迁移包口令不能为空")
	}
	return passphrase, nil
}

func runExport(args []string) int {
	flags := flag.NewFlagSet("export", flag.ContinueOnError)
	flags.SetOutput(os.Stderr)
	output := flags.String("output", "", "output Markdown path")
	overwrite := flags.Bool("overwrite", false, "replace an existing output file")
	passphraseStdin := flags.Bool("passphrase-stdin", false, "read the export passphrase once from stdin for local automation")
	if err := flags.Parse(args); err != nil {
		return 2
	}
	if flags.NArg() != 0 {
		fmt.Fprintf(os.Stderr, "error: export 不接受多余位置参数\n")
		return 2
	}
	var passphrase string
	var err error
	if *passphraseStdin {
		passphrase, err = readPassphraseFromStdin()
	} else {
		passphrase, err = promptNewPassphrase()
	}
	if err != nil {
		fmt.Fprintf(os.Stderr, "error: %v\n", err)
		return 2
	}
	path := *output
	if path == "" {
		path = defaultTransferPath()
	}
	if err := exportCredentials(path, passphrase, *overwrite, windowsCredentialStore{}); err != nil {
		fmt.Fprintf(os.Stderr, "error: %v\n", err)
		return 2
	}
	fmt.Printf("export ok: %s\n", path)
	fmt.Println("文件只包含凭据标识和加密负载；导入验证成功后请删除该迁移文件。")
	return 0
}

func runImport(args []string) int {
	flags := flag.NewFlagSet("import", flag.ContinueOnError)
	flags.SetOutput(os.Stderr)
	input := flags.String("input", "", "input Markdown path")
	overwrite := flags.Bool("overwrite", false, "replace existing Windows credential targets")
	if err := flags.Parse(args); err != nil {
		return 2
	}
	if flags.NArg() != 0 {
		fmt.Fprintf(os.Stderr, "error: import 不接受多余位置参数\n")
		return 2
	}
	passphrase, err := promptExistingPassphrase()
	if err != nil {
		fmt.Fprintf(os.Stderr, "error: %v\n", err)
		return 2
	}
	path := *input
	if path == "" {
		path = defaultTransferPath()
	}
	result, err := importCredentials(path, passphrase, *overwrite, windowsCredentialStore{})
	if err != nil {
		fmt.Fprintf(os.Stderr, "error: %v\n", err)
		return 2
	}
	for _, target := range result.Imported {
		fmt.Printf("imported: %s\n", target)
	}
	for _, target := range result.Skipped {
		fmt.Printf("skipped existing: %s\n", target)
	}
	fmt.Printf("import ok: imported=%d skipped=%d\n", len(result.Imported), len(result.Skipped))
	return 0
}

func run(args []string) int {
	if len(args) == 0 {
		printUsage()
		return 2
	}
	switch args[0] {
	case "export":
		return runExport(args[1:])
	case "import":
		return runImport(args[1:])
	case "-h", "--help", "help":
		printUsage()
		return 0
	default:
		fmt.Fprintf(os.Stderr, "error: 未知操作 %q\n", args[0])
		printUsage()
		return 2
	}
}

func main() {
	os.Exit(run(os.Args[1:]))
}

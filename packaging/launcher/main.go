// MixFleet desktop launcher for Windows.
//
// Responsibilities:
//   - single instance per user session (named mutex; second launch re-opens the UI)
//   - start the bundled Python app and the bundled Chromium UI window inside one Job Object
//   - data lives in %LOCALAPPDATA%\MixFleet (per-user, works when installed read-only under Program Files)
//   - import a legacy portable "<install dir>\data" folder on first run without touching the original files
//   - close everything cleanly when the UI window is closed, or when asked via `--quit`
package main

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
	"unsafe"
)

const (
	appDisplayName  = "MixFleet"
	mutexName       = `Local\MixFleet.App.SingleInstance`
	quitEventName   = `Local\MixFleet.App.Quit`
	processAccess   = 0x001F0FFF // PROCESS_ALL_ACCESS (AssignProcessToJobObject needs SET_QUOTA + TERMINATE)
	createNoWindow  = 0x08000000
	jobKillOnClose  = 0x00002000
	mbOK            = 0x00000000
	mbIconError     = 0x00000010
	mbIconWarning   = 0x00000030
	mbIconInfo      = 0x00000040
	logLimitBytes   = 5 * 1024 * 1024
	maxLogTailLines = 14
)

// version is injected with -ldflags "-X main.version=<semver>".
var version = "0.0.0"

var (
	kernel32                    = syscall.NewLazyDLL("kernel32.dll")
	user32                      = syscall.NewLazyDLL("user32.dll")
	procCreateMutexW            = kernel32.NewProc("CreateMutexW")
	procReleaseMutex            = kernel32.NewProc("ReleaseMutex")
	procCreateEventW            = kernel32.NewProc("CreateEventW")
	procOpenEventW              = kernel32.NewProc("OpenEventW")
	procSetEvent                = kernel32.NewProc("SetEvent")
	procCreateJobObjectW        = kernel32.NewProc("CreateJobObjectW")
	procSetInformationJobObject = kernel32.NewProc("SetInformationJobObject")
	procAssignProcessToJob      = kernel32.NewProc("AssignProcessToJobObject")
	procTerminateJobObject      = kernel32.NewProc("TerminateJobObject")
	procOpenProcess             = kernel32.NewProc("OpenProcess")
	procWaitForMultipleObjects  = kernel32.NewProc("WaitForMultipleObjects")
	procMessageBoxW             = user32.NewProc("MessageBoxW")
)

// ---------------------------------------------------------------------------- Win32 helpers

type jobBasicLimitInformation struct {
	PerProcessUserTimeLimit int64
	PerJobUserTimeLimit     int64
	LimitFlags              uint32
	MinimumWorkingSetSize   uintptr
	MaximumWorkingSetSize   uintptr
	ActiveProcessLimit      uint32
	Affinity                uintptr
	PriorityClass           uint32
	SchedulingClass         uint32
}

type jobIOCounters struct {
	ReadOperationCount  uint64
	WriteOperationCount uint64
	OtherOperationCount uint64
	ReadTransferCount   uint64
	WriteTransferCount  uint64
	OtherTransferCount  uint64
}

type jobExtendedLimitInformation struct {
	BasicLimitInformation jobBasicLimitInformation
	IoInfo                jobIOCounters
	ProcessMemoryLimit    uintptr
	JobMemoryLimit        uintptr
	PeakProcessMemoryUsed uintptr
	PeakJobMemoryUsed     uintptr
}

type jobObject struct {
	handle syscall.Handle
}

func newJobObject() (*jobObject, error) {
	r1, _, e1 := procCreateJobObjectW.Call(0, 0)
	if r1 == 0 {
		return nil, errorFromCall(e1)
	}
	info := jobExtendedLimitInformation{}
	info.BasicLimitInformation.LimitFlags = jobKillOnClose
	r2, _, e2 := procSetInformationJobObject.Call(r1, 9, uintptr(unsafe.Pointer(&info)), unsafe.Sizeof(info))
	if r2 == 0 {
		syscall.CloseHandle(syscall.Handle(r1))
		return nil, errorFromCall(e2)
	}
	return &jobObject{handle: syscall.Handle(r1)}, nil
}

// openOwnedProcess opens a waitable/terminable handle to a child we started.
func openOwnedProcess(pid int) (syscall.Handle, error) {
	r1, _, e1 := procOpenProcess.Call(uintptr(processAccess), 0, uintptr(uint32(pid)))
	if r1 == 0 {
		return 0, errorFromCall(e1)
	}
	return syscall.Handle(r1), nil
}

// add assigns an already opened process handle to the job.
func (j *jobObject) add(handle syscall.Handle) error {
	r2, _, e2 := procAssignProcessToJob.Call(uintptr(j.handle), uintptr(handle))
	if r2 == 0 {
		return errorFromCall(e2)
	}
	return nil
}

func (j *jobObject) terminate() {
	if j == nil || j.handle == 0 {
		return
	}
	procTerminateJobObject.Call(uintptr(j.handle), 1)
}

func (j *jobObject) close() {
	if j == nil || j.handle == 0 {
		return
	}
	syscall.CloseHandle(j.handle)
	j.handle = 0
}

func errorFromCall(e error) error {
	if errno, ok := e.(syscall.Errno); ok && errno != 0 {
		return errno
	}
	return errors.New("win32 call failed")
}

func createMutex(name string) (syscall.Handle, bool, error) {
	ptr, err := syscall.UTF16PtrFromString(name)
	if err != nil {
		return 0, false, err
	}
	r1, _, e1 := procCreateMutexW.Call(0, 0, uintptr(unsafe.Pointer(ptr)))
	if r1 == 0 {
		return 0, false, errorFromCall(e1)
	}
	if errno, ok := e1.(syscall.Errno); ok && errno == 183 { // ERROR_ALREADY_EXISTS
		return syscall.Handle(r1), true, nil
	}
	return syscall.Handle(r1), false, nil
}

func releaseMutex(h syscall.Handle) {
	if h != 0 {
		procReleaseMutex.Call(uintptr(h))
		syscall.CloseHandle(h)
	}
}

func createQuitEvent() syscall.Handle {
	ptr, err := syscall.UTF16PtrFromString(quitEventName)
	if err != nil {
		return 0
	}
	r1, _, _ := procCreateEventW.Call(0, 1, 0, uintptr(unsafe.Pointer(ptr)))
	return syscall.Handle(r1)
}

func signalQuit() bool {
	ptr, err := syscall.UTF16PtrFromString(quitEventName)
	if err != nil {
		return false
	}
	r1, _, _ := procOpenEventW.Call(0x0002, 0, uintptr(unsafe.Pointer(ptr))) // EVENT_MODIFY_STATE
	if r1 == 0 {
		return false
	}
	defer syscall.CloseHandle(syscall.Handle(r1))
	ok, _, _ := procSetEvent.Call(r1)
	return ok != 0
}

// waitAny waits up to ms milliseconds; returns the signaled index (or -1 on timeout/failure).
func waitAny(handles []syscall.Handle, ms uint32) int {
	if len(handles) == 0 {
		time.Sleep(time.Duration(ms) * time.Millisecond)
		return -1
	}
	r1, _, _ := procWaitForMultipleObjects.Call(uintptr(uint32(len(handles))), uintptr(unsafe.Pointer(&handles[0])), 0, uintptr(ms))
	if r1 >= 0x80 { // WAIT_ABANDONED_0 and above (timeout / failed)
		return -1
	}
	return int(r1)
}

func messageBox(title, text string, flags uintptr) {
	t, err1 := syscall.UTF16PtrFromString(text)
	c, err2 := syscall.UTF16PtrFromString(title)
	if err1 != nil || err2 != nil {
		return
	}
	procMessageBoxW.Call(0, uintptr(unsafe.Pointer(t)), uintptr(unsafe.Pointer(c)), flags)
}

// ---------------------------------------------------------------------------- logging

type logger struct {
	mu sync.Mutex
	f  *os.File
}

func (l *logger) printf(format string, args ...interface{}) {
	if l == nil || l.f == nil {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	fmt.Fprintf(l.f, "%s %s\n", time.Now().Format("2006-01-02 15:04:05.000"), fmt.Sprintf(format, args...))
}

func openRotating(path string, limit int64) (*os.File, error) {
	_ = os.MkdirAll(filepath.Dir(path), 0o755)
	if st, err := os.Stat(path); err == nil && st.Size() > limit {
		_ = os.Remove(path + ".1")
		_ = os.Rename(path, path+".1")
	}
	return os.OpenFile(path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
}

func tailLines(path string, n int) string {
	data, err := os.ReadFile(path)
	if err != nil {
		return ""
	}
	lines := strings.Split(strings.TrimRight(string(data), "\r\n"), "\n")
	if len(lines) > n {
		lines = lines[len(lines)-n:]
	}
	out := strings.Join(lines, "\n")
	out = strings.ReplaceAll(out, "\r", "")
	if len(out) > 1600 {
		out = out[len(out)-1600:]
	}
	return strings.TrimSpace(out)
}

// ---------------------------------------------------------------------------- model

type options struct {
	showVersion bool
	quit        bool
	noWindow    bool
	dataDir     string
	port        int
	debug       bool
}

type readyInfo struct {
	URL     string `json:"url"`
	Port    int    `json:"port"`
	PID     int    `json:"pid"`
	Version string `json:"version"`
	DataDir string `json:"data_dir"`
	ReadyAt string `json:"ready_at"`
}

type runtimeInfo struct {
	URL         string `json:"url"`
	Port        int    `json:"port"`
	PythonPID   int    `json:"python_pid"`
	UIPID       int    `json:"ui_pid,omitempty"`
	LauncherPID int    `json:"launcher_pid"`
	Version     string `json:"version"`
	DataDir     string `json:"data_dir"`
	StartedAt   string `json:"started_at"`
	Launcher    string `json:"launcher"`
}

func parseArgs(args []string) options {
	opts := options{port: 8765}
	for i := 0; i < len(args); i++ {
		arg := args[i]
		switch arg {
		case "--version", "-version", "/version":
			opts.showVersion = true
		case "--help", "-h", "-help", "/?":
			opts.showVersion = true
		case "--quit":
			opts.quit = true
		case "--no-window", "--no-browser":
			opts.noWindow = true
		case "--debug":
			opts.debug = true
		case "--data-dir":
			if i+1 < len(args) {
				i++
				opts.dataDir = strings.Trim(args[i], `"`)
			}
		case "--port":
			if i+1 < len(args) {
				i++
				if v, err := strconv.Atoi(args[i]); err == nil && v > 0 && v < 65536 {
					opts.port = v
				}
			}
		default:
			if strings.HasPrefix(arg, "--data-dir=") {
				opts.dataDir = strings.Trim(strings.TrimPrefix(arg, "--data-dir="), `"`)
			} else if strings.HasPrefix(arg, "--port=") {
				if v, err := strconv.Atoi(strings.TrimPrefix(arg, "--port=")); err == nil && v > 0 && v < 65536 {
					opts.port = v
				}
			}
		}
	}
	return opts
}

// ---------------------------------------------------------------------------- helpers

var httpClient = &http.Client{
	Timeout:   1500 * time.Millisecond,
	Transport: &http.Transport{Proxy: nil, DisableKeepAlives: true},
}

func healthOK(baseURL string) bool {
	resp, err := httpClient.Get(strings.TrimRight(baseURL, "/") + "/api/health")
	if err != nil {
		return false
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return false
	}
	var payload struct {
		OK bool `json:"ok"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 4096)).Decode(&payload); err != nil {
		return false
	}
	return payload.OK
}

func requestShutdown(baseURL, token string) bool {
	req, err := http.NewRequest("POST", strings.TrimRight(baseURL, "/")+"/api/shutdown", strings.NewReader("{}"))
	if err != nil {
		return false
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-MixFleet-Token", token)
	resp, err := httpClient.Do(req)
	if err != nil {
		return false
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, resp.Body)
	return resp.StatusCode == 200
}

func newSessionToken() string {
	buf := make([]byte, 16)
	if _, err := rand.Read(buf); err != nil {
		return strconv.FormatInt(time.Now().UnixNano(), 16)
	}
	return hex.EncodeToString(buf)
}

func writeJSONAtomic(path string, v interface{}) error {
	data, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		return err
	}
	tmp := fmt.Sprintf("%s.%d.tmp", path, os.Getpid())
	if err := os.WriteFile(tmp, data, 0o644); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

func readRuntimeInfo(path string) *runtimeInfo {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil
	}
	var rt runtimeInfo
	if err := json.Unmarshal(data, &rt); err != nil || rt.URL == "" {
		return nil
	}
	return &rt
}

func fileExists(path string) bool {
	st, err := os.Stat(path)
	return err == nil && !st.IsDir()
}

func findChromium(appDir string) string {
	for _, rel := range []string{
		filepath.Join("runtime", "chromium", "chrome-win64", "chrome.exe"),
		filepath.Join("runtime", "chromium", "chrome-win", "chrome.exe"),
	} {
		candidate := filepath.Join(appDir, rel)
		if fileExists(candidate) {
			return candidate
		}
	}
	return ""
}

func chromiumArgs(url, profile string) []string {
	return []string{
		"--app=" + url,
		"--user-data-dir=" + profile,
		"--window-size=1360,920",
		"--no-first-run",
		"--no-default-browser-check",
		"--disable-features=Translate",
		"--disable-background-mode",
	}
}

func openWindowDetached(chromium, url, profile string) {
	_ = os.MkdirAll(profile, 0o755)
	if chromium != "" {
		cmd := exec.Command(chromium, chromiumArgs(url, profile)...)
		_ = cmd.Start()
		go func() { _ = cmd.Wait() }()
		return
	}
	_ = exec.Command("rundll32", "url.dll,FileProtocolHandler", url).Start()
}

func resolveDataDir(flagValue string) string {
	if flagValue != "" {
		return filepath.Clean(flagValue)
	}
	if env := strings.TrimSpace(os.Getenv("MIXFLEET_DATA_DIR")); env != "" {
		return filepath.Clean(strings.Trim(env, `"`))
	}
	base := os.Getenv("LOCALAPPDATA")
	if base == "" {
		if dir, err := os.UserConfigDir(); err == nil {
			base = dir
		} else {
			base = os.TempDir()
		}
	}
	return filepath.Join(base, appDisplayName)
}

func samePath(a, b string) bool {
	aa, errA := filepath.Abs(a)
	bb, errB := filepath.Abs(b)
	if errA != nil || errB != nil {
		return a == b
	}
	return strings.EqualFold(filepath.Clean(aa), filepath.Clean(bb))
}

// migrateLegacyData copies a portable "data" folder placed next to MixFleet.exe into the
// per-user data dir. The legacy folder is never modified or deleted.
func migrateLegacyData(appDir, dataDir string, log *logger) {
	legacy := filepath.Join(appDir, "data")
	if samePath(legacy, dataDir) {
		return
	}
	if st, err := os.Stat(legacy); err != nil || !st.IsDir() {
		return
	}
	if fileExists(filepath.Join(dataDir, "state.json")) {
		return
	}
	if !fileExists(filepath.Join(legacy, "state.json")) && !fileExists(filepath.Join(legacy, "settings.json")) {
		return
	}
	skipDirs := map[string]bool{"work": true, "chromium-profile": true, "logs": true, "run": true}
	var files int
	var total int64
	_ = filepath.Walk(legacy, func(path string, info os.FileInfo, err error) error {
		if err != nil {
			return nil
		}
		rel, relErr := filepath.Rel(legacy, path)
		if relErr != nil || rel == "." {
			return nil
		}
		first := strings.Split(rel, string(os.PathSeparator))[0]
		if info.IsDir() {
			if skipDirs[first] {
				return filepath.SkipDir
			}
			return nil
		}
		if skipDirs[first] || strings.HasSuffix(strings.ToLower(info.Name()), ".lock") {
			return nil
		}
		dst := filepath.Join(dataDir, rel)
		if fileExists(dst) {
			return nil
		}
		if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
			return nil
		}
		if err := copyFile(path, dst); err != nil {
			log.printf("migrate: skip %s (%v)", rel, err)
			return nil
		}
		files++
		total += info.Size()
		return nil
	})
	if files > 0 {
		log.printf("migrated legacy data from %s: files=%d bytes=%d", legacy, files, total)
		_ = writeJSONAtomic(filepath.Join(dataDir, "migration.json"), map[string]interface{}{
			"source":     legacy,
			"migrated_at": time.Now().Format(time.RFC3339),
			"files":      files,
			"bytes":      total,
		})
	}
}

func copyFile(src, dst string) error {
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()
	out, err := os.OpenFile(dst, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o644)
	if err != nil {
		return err
	}
	_, copyErr := io.Copy(out, in)
	closeErr := out.Close()
	if copyErr != nil {
		return copyErr
	}
	return closeErr
}

func killTreeFallback(pid int) {
	if pid <= 0 {
		return
	}
	cmd := exec.Command("taskkill", "/F", "/T", "/PID", strconv.Itoa(pid))
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: createNoWindow}
	_ = cmd.Run()
}

// ---------------------------------------------------------------------------- main flow

func main() {
	os.Exit(run())
}

func run() int {
	opts := parseArgs(os.Args[1:])
	if opts.showVersion {
		fmt.Println(appDisplayName + " " + version)
		return 0
	}
	if opts.quit {
		if signalQuit() {
			return 0
		}
		fmt.Println("MixFleet is not running.")
		return 1
	}

	exePath, err := os.Executable()
	if err != nil {
		messageBox(appDisplayName, "无法确定程序位置："+err.Error(), mbIconError)
		return 1
	}
	if resolved, err := filepath.EvalSymlinks(exePath); err == nil {
		exePath = resolved
	}
	appDir := filepath.Dir(exePath)
	dataDir := resolveDataDir(opts.dataDir)
	logsDir := filepath.Join(dataDir, "logs")
	runDir := filepath.Join(dataDir, "run")
	runtimePath := filepath.Join(dataDir, "runtime.json")
	readyPath := filepath.Join(runDir, "app-ready.json")

	mutex, alreadyRunning, err := createMutex(mutexName)
	if err != nil {
		messageBox(appDisplayName, "无法创建单实例锁："+err.Error(), mbIconError)
		return 1
	}
	if alreadyRunning {
		rt := readRuntimeInfo(runtimePath)
		if rt != nil && healthOK(rt.URL) {
			if !opts.noWindow {
				openWindowDetached(findChromium(appDir), rt.URL, filepath.Join(dataDir, "chromium-profile"))
			}
			return 0
		}
		messageBox(appDisplayName, "MixFleet 已经在运行中。\n如果界面窗口没有出现，请稍等几秒，或查看任务栏中已打开的窗口。", mbIconInfo|mbOK)
		syscall.CloseHandle(mutex)
		return 0
	}
	defer releaseMutex(mutex)

	appPy := filepath.Join(appDir, "app.py")
	pythonExe := filepath.Join(appDir, "runtime", "python", "python.exe")
	if !fileExists(pythonExe) || !fileExists(appPy) {
		messageBox(appDisplayName, "安装不完整：找不到 app.py 或内置 Python 运行时。\n\n请重新运行 MixFleet 安装程序。", mbIconError|mbOK)
		return 2
	}

	_ = os.MkdirAll(logsDir, 0o755)
	_ = os.MkdirAll(runDir, 0o755)
	_ = os.Remove(readyPath)
	_ = os.Remove(runtimePath)

	logFile, logErr := openRotating(filepath.Join(logsDir, "launcher.log"), logLimitBytes)
	log := &logger{f: logFile}
	if logFile != nil {
		defer logFile.Close()
	}
	started := time.Now()
	if logErr != nil {
		log.printf("warning: cannot open launcher log: %v", logErr)
	}
	log.printf("launcher start version=%s appDir=%s dataDir=%s noWindow=%v", version, appDir, dataDir, opts.noWindow)

	migrateLegacyData(appDir, dataDir, log)

	appLog, appLogErr := openRotating(filepath.Join(logsDir, "app.log"), logLimitBytes)
	if appLog != nil {
		defer appLog.Close()
	}
	if appLogErr != nil {
		log.printf("warning: cannot open app log: %v", appLogErr)
	}

	quitEvent := createQuitEvent()
	if quitEvent != 0 {
		defer syscall.CloseHandle(quitEvent)
	}

	job, err := newJobObject()
	if err != nil {
		log.printf("failed to create job object: %v", err)
		messageBox(appDisplayName, "无法创建进程任务对象，MixFleet 无法启动。\n"+err.Error(), mbIconError)
		return 2
	}
	defer job.close()

	token := newSessionToken()
	cmd := exec.Command(
		pythonExe, appPy,
		"--no-browser",
		"--port", strconv.Itoa(opts.port),
		"--data-dir", dataDir,
		"--ready-file", readyPath,
	)
	cmd.Dir = appDir
	env := os.Environ()
	env = append(env,
		"PYTHONUTF8=1",
		"PYTHONIOENCODING=utf-8",
		"PYTHONUNBUFFERED=1",
		"MIXFLEET_SHUTDOWN_TOKEN="+token,
		"PLAYWRIGHT_BROWSERS_PATH="+filepath.Join(appDir, "runtime", "chromium"),
	)
	cmd.Env = env
	if appLog != nil {
		cmd.Stdout = appLog
		cmd.Stderr = appLog
	}
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: createNoWindow}

	tPython := time.Now()
	if err := cmd.Start(); err != nil {
		log.printf("python start failed: %v", err)
		messageBox(appDisplayName, "无法启动内置 Python：\n"+err.Error()+"\n\n请重新安装 MixFleet。", mbIconError)
		return 2
	}
	pyHandle, openErr := openOwnedProcess(cmd.Process.Pid)
	if openErr != nil {
		log.printf("warning: cannot open python process handle: %v", openErr)
	}
	jobAssigned := true
	if pyHandle != 0 {
		if aerr := job.add(pyHandle); aerr != nil {
			jobAssigned = false
			log.printf("warning: cannot assign python to job: %v (using tree-kill fallback)", aerr)
		}
	} else {
		jobAssigned = false
	}
	pyExited := make(chan struct{})
	go func() {
		_ = cmd.Wait()
		close(pyExited)
	}()
	log.printf("python started pid=%d", cmd.Process.Pid)

	var ready *readyInfo
	deadline := time.Now().Add(60 * time.Second)
waitReady:
	for time.Now().Before(deadline) {
		select {
		case <-pyExited:
			code := -1
			if cmd.ProcessState != nil {
				code = cmd.ProcessState.ExitCode()
			}
			log.printf("python exited before ready code=%d", code)
			tail := tailLines(filepath.Join(logsDir, "app.log"), maxLogTailLines)
			job.terminate()
			messageBox(appDisplayName, fmt.Sprintf("MixFleet 启动失败：后台服务提前退出（代码 %d）。\n\n日志：%s\n\n%s", code, filepath.Join(logsDir, "app.log"), tail), mbIconError|mbOK)
			return 3
		default:
		}
		if data, readErr := os.ReadFile(readyPath); readErr == nil && len(data) > 0 {
			var ri readyInfo
			if json.Unmarshal(data, &ri) == nil && ri.URL != "" && healthOK(ri.URL) {
				ready = &ri
				break waitReady
			}
		}
		time.Sleep(40 * time.Millisecond)
	}
	if ready == nil {
		log.printf("app did not become ready within 60s")
		job.terminate()
		tail := tailLines(filepath.Join(logsDir, "app.log"), maxLogTailLines)
		messageBox(appDisplayName, "MixFleet 启动超时：后台服务 60 秒内没有就绪。\n\n日志："+filepath.Join(logsDir, "app.log")+"\n\n"+tail, mbIconError|mbOK)
		return 3
	}
	tReady := time.Now()
	log.printf("app ready pid=%d port=%d url=%s ready_ms=%d", ready.PID, ready.Port, ready.URL, tReady.Sub(tPython).Milliseconds())

	rt := runtimeInfo{
		URL:         ready.URL,
		Port:        ready.Port,
		PythonPID:   cmd.Process.Pid,
		LauncherPID: os.Getpid(),
		Version:     version,
		DataDir:     dataDir,
		StartedAt:   time.Now().Format(time.RFC3339),
		Launcher:    exePath,
	}
	_ = writeJSONAtomic(runtimePath, rt)

	// UI window (owned by this launcher, part of the same job).
	profile := filepath.Join(dataDir, "chromium-profile")
	var uiHandle syscall.Handle
	uiLaunched := false
	if !opts.noWindow {
		chromium := findChromium(appDir)
		if chromium != "" {
			_ = os.MkdirAll(profile, 0o755)
			uiCmd := exec.Command(chromium, chromiumArgs(ready.URL, profile)...)
			uiCmd.Dir = appDir
			tUI := time.Now()
			if uiCmd.Start() == nil {
				uiLaunched = true
				if h, oerr := openOwnedProcess(uiCmd.Process.Pid); oerr == nil {
					uiHandle = h
					if jobAssigned {
						if aerr := job.add(h); aerr != nil {
							log.printf("warning: cannot assign chromium to job: %v", aerr)
						}
					}
				} else {
					log.printf("warning: cannot open chromium process handle: %v", oerr)
				}
				rt.UIPID = uiCmd.Process.Pid
				_ = writeJSONAtomic(runtimePath, rt)
				go func() { _ = uiCmd.Wait() }()
				log.printf("ui started pid=%d chromium=%s launch_ms=%d", uiCmd.Process.Pid, chromium, time.Since(tUI).Milliseconds())
			} else {
				log.printf("chromium start failed: %v; falling back to default browser", uiCmd.Err)
			}
		}
		if !uiLaunched {
			_ = exec.Command("rundll32", "url.dll,FileProtocolHandler", ready.URL).Start()
			log.printf("ui fallback: default browser")
		}
	}

	// Wait for: quit signal / python exit / UI window closed.
	handles := make([]syscall.Handle, 0, 3)
	indexOf := map[string]int{}
	if quitEvent != 0 {
		indexOf["quit"] = len(handles)
		handles = append(handles, quitEvent)
	}
	if pyHandle != 0 {
		indexOf["python"] = len(handles)
		handles = append(handles, pyHandle)
	}
	if uiHandle != 0 {
		indexOf["ui"] = len(handles)
		handles = append(handles, uiHandle)
	}
	reason := "unknown"
	for {
		idx := waitAny(handles, 500)
		if idx < 0 {
			continue
		}
		matched := ""
		for name, i := range indexOf {
			if i == idx {
				matched = name
			}
		}
		switch matched {
		case "quit":
			reason = "quit-signal"
		case "python":
			reason = "python-exited"
		case "ui":
			reason = "ui-closed"
		default:
			continue
		}
		break
	}
	log.printf("shutdown reason=%s uptime_ms=%d", reason, time.Since(started).Milliseconds())

	exitCode := 0
	if reason == "python-exited" {
		code := -1
		if cmd.ProcessState != nil {
			code = cmd.ProcessState.ExitCode()
		}
		log.printf("python exited unexpectedly code=%d", code)
		tail := tailLines(filepath.Join(logsDir, "app.log"), maxLogTailLines)
		messageBox(appDisplayName, fmt.Sprintf("MixFleet 后台服务意外退出（代码 %d）。\n\n日志：%s\n\n%s", code, filepath.Join(logsDir, "app.log"), tail), mbIconError|mbOK)
		exitCode = 3
	}

	if reason != "python-exited" {
		// Ask python to stop cleanly (runs core.shutdown: cancels jobs, stops ffmpeg).
		ok := requestShutdown(ready.URL, token)
		log.printf("graceful shutdown requested ok=%v", ok)
		if pyHandle != 0 {
			stopDeadline := time.Now().Add(6 * time.Second)
			for time.Now().Before(stopDeadline) {
				if idx := waitAny([]syscall.Handle{pyHandle}, 150); idx == 0 {
					break
				}
			}
		}
	}

	// Kill whatever is left (chromium helpers, ffmpeg, hung python) and release handles.
	if jobAssigned {
		job.terminate()
		if uiHandle != 0 {
			_ = waitAny([]syscall.Handle{uiHandle}, 1500)
		}
	} else {
		if uiHandle != 0 {
			killTreeFallback(rt.UIPID)
			_ = waitAny([]syscall.Handle{uiHandle}, 1500)
		}
		killTreeFallback(rt.PythonPID)
	}
	if uiHandle != 0 {
		syscall.CloseHandle(uiHandle)
	}
	if pyHandle != 0 {
		syscall.CloseHandle(pyHandle)
	}
	_ = os.Remove(runtimePath)
	_ = os.Remove(readyPath)
	log.printf("launcher exit code=%d total_ms=%d logs=%s", exitCode, time.Since(started).Milliseconds(), filepath.Join(logsDir, "launcher.log"))
	return exitCode
}

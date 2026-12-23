// MixFleet desktop launcher for Windows.
//
// Responsibilities:
//   - single instance per user session (named mutex; second launch activates the existing UI)
//   - start the bundled Python app inside one Job Object
//   - show the local Web UI in a native WebView2 window (default), or fall back to a
//     system Edge / bundled Chromium `--app` window / default browser (switchable via env)
//   - data lives in %LOCALAPPDATA%\MixFleet (per-user, works when installed read-only under Program Files)
//   - import a legacy portable "<install dir>\data" folder on first run without touching the original files
//   - close everything cleanly when the UI window is closed, or when asked via `--quit`
//
// Window / browser policy (all overridable, documented in README):
//   MIXFLEET_UI_SHELL=webview2|edge|chromium|browser   (default: webview2)
//   MIXFLEET_WEBVIEW2_MISSING=fallback|prompt          (default: fallback)
//   MIXFLEET_WINDOW_TITLE / MIXFLEET_APP_USER_MODEL_ID (defaults from brand.json / MixFleet.Desktop.1)
//   WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS / MIXFLEET_WEBVIEW2_BROWSER_ARGS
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
	"runtime"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
	"unsafe"

	webview2 "github.com/jchv/go-webview2"
	"github.com/jchv/go-webview2/webviewloader"
	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"
)

const (
	appDisplayName    = "MixFleet"
	mutexName         = `Local\MixFleet.App.SingleInstance`
	quitEventName     = `Local\MixFleet.App.Quit`
	activateEventName = `Local\MixFleet.App.Activate`
	defaultWindowName = "MixFleet — 批量混剪 × 多平台多账号发布"
	defaultAUMID      = "MixFleet.Desktop.1"
	uiWindowWidth     = 1360
	uiWindowHeight    = 920
	processAccess     = 0x001F0FFF // PROCESS_ALL_ACCESS (AssignProcessToJobObject needs SET_QUOTA + TERMINATE)
	createNoWindow    = 0x08000000
	jobKillOnClose    = 0x00002000
	mbOK              = 0x00000000
	mbIconError       = 0x00000010
	mbIconWarning     = 0x00000030
	mbIconInfo        = 0x00000040
	logLimitBytes     = 5 * 1024 * 1024
	maxLogTailLines   = 14
	wmClose           = 0x0010
	wmSetIcon         = 0x0080
	iconSmall         = 0
	iconBig           = 1
	swShow            = 5
	swRestore         = 9
	swpNoZOrder       = 0x0004
	spiGetWorkArea    = 0x0030
)

// version is injected with -ldflags "-X main.version=<semver>".
var version = "0.0.0"

var (
	kernel32                         = syscall.NewLazyDLL("kernel32.dll")
	user32                           = syscall.NewLazyDLL("user32.dll")
	shell32                          = syscall.NewLazyDLL("shell32.dll")
	procCreateMutexW                 = kernel32.NewProc("CreateMutexW")
	procReleaseMutex                 = kernel32.NewProc("ReleaseMutex")
	procCreateEventW                 = kernel32.NewProc("CreateEventW")
	procOpenEventW                   = kernel32.NewProc("OpenEventW")
	procSetEvent                     = kernel32.NewProc("SetEvent")
	procCreateJobObjectW             = kernel32.NewProc("CreateJobObjectW")
	procSetInformationJobObject      = kernel32.NewProc("SetInformationJobObject")
	procAssignProcessToJob           = kernel32.NewProc("AssignProcessToJobObject")
	procTerminateJobObject           = kernel32.NewProc("TerminateJobObject")
	procOpenProcess                  = kernel32.NewProc("OpenProcess")
	procWaitForMultipleObjects       = kernel32.NewProc("WaitForMultipleObjects")
	procMessageBoxW                  = user32.NewProc("MessageBoxW")
	procPostMessageW                 = user32.NewProc("PostMessageW")
	procShowWindow                   = user32.NewProc("ShowWindow")
	procSetForegroundWindow          = user32.NewProc("SetForegroundWindow")
	procIsIconic                     = user32.NewProc("IsIconic")
	procSetWindowPos                 = user32.NewProc("SetWindowPos")
	procSystemParametersInfoW        = user32.NewProc("SystemParametersInfoW")
	procSendMessageW                 = user32.NewProc("SendMessageW")
	procSetClassLongPtrW             = user32.NewProc("SetClassLongPtrW")
	procDestroyWindow                = user32.NewProc("DestroyWindow")
	procFindWindowW                  = user32.NewProc("FindWindowW")
	procExtractIconExW               = shell32.NewProc("ExtractIconExW")
	procSetCurrentProcessExplicitAUMID = shell32.NewProc("SetCurrentProcessExplicitAppUserModelID")
	procSetProcessDpiAwarenessContext = user32.NewProc("SetProcessDpiAwarenessContext")
	// negative-selector constants converted through variables (constant -> uintptr overflow otherwise)
	gclpHIcon      uintptr
	gclpHIconSm    uintptr
	dpiAwareV2Ctx  uintptr
)

func init() {
	h := int32(-14) // GCLP_HICON
	hs := int32(-34) // GCLP_HICONSM
	ctx := int32(-4) // DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
	gclpHIcon = uintptr(h)
	gclpHIconSm = uintptr(hs)
	dpiAwareV2Ctx = uintptr(ctx)
}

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

type rect32 struct {
	Left, Top, Right, Bottom int32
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

func createEvent(name string, manualReset bool) syscall.Handle {
	ptr, err := syscall.UTF16PtrFromString(name)
	if err != nil {
		return 0
	}
	manual := uintptr(0)
	if manualReset {
		manual = 1
	}
	r1, _, _ := procCreateEventW.Call(0, manual, 0, uintptr(unsafe.Pointer(ptr)))
	return syscall.Handle(r1)
}

func createQuitEvent() syscall.Handle {
	return createEvent(quitEventName, true)
}

func signalEvent(name string) bool {
	ptr, err := syscall.UTF16PtrFromString(name)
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

func signalQuit() bool { return signalEvent(quitEventName) }

// signalActivate wakes an existing WebView2 launcher so it restores its window.
// It returns false when the running instance is not a WebView2 shell.
func signalActivate() bool { return signalEvent(activateEventName) }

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

func setProcessIdentity(aumid string) {
	procSetProcessDpiAwarenessContext.Call(dpiAwareV2Ctx)
	if ptr, err := syscall.UTF16PtrFromString(aumid); err == nil {
		procSetCurrentProcessExplicitAUMID.Call(uintptr(unsafe.Pointer(ptr)))
	}
}

func postWindowClose(hwnd uintptr) {
	if hwnd != 0 {
		procPostMessageW.Call(hwnd, wmClose, 0, 0)
	}
}

func showAndForeground(hwnd uintptr) {
	if hwnd == 0 {
		return
	}
	iconic, _, _ := procIsIconic.Call(hwnd)
	if iconic != 0 {
		procShowWindow.Call(hwnd, swRestore)
	} else {
		procShowWindow.Call(hwnd, swShow)
	}
	procSetForegroundWindow.Call(hwnd)
}

// setWindowIcons extracts the MixFleet icon from our own exe and applies it as
// both the window icons (WM_SETICON) and the class icons (taskbar / Alt+Tab).
func setWindowIcons(hwnd uintptr, exe string) bool {
	exePtr, err := syscall.UTF16PtrFromString(exe)
	if err != nil {
		return false
	}
	var big, small uintptr
	n, _, _ := procExtractIconExW.Call(uintptr(unsafe.Pointer(exePtr)), 0, uintptr(unsafe.Pointer(&big)), uintptr(unsafe.Pointer(&small)), 1)
	if n == 0 {
		return false
	}
	ok := false
	if small != 0 {
		procSendMessageW.Call(hwnd, wmSetIcon, iconSmall, small)
		procSetClassLongPtrW.Call(hwnd, gclpHIconSm, small)
		ok = true
	}
	if big != 0 {
		procSendMessageW.Call(hwnd, wmSetIcon, iconBig, big)
		procSetClassLongPtrW.Call(hwnd, gclpHIcon, big)
		ok = true
	}
	return ok
}

// styleWindow sizes the window to 1360x920 (clamped to the work area) and centers it.
func styleWindow(hwnd uintptr, width, height int) {
	if hwnd == 0 {
		return
	}
	var work rect32
	ok, _, _ := procSystemParametersInfoW.Call(spiGetWorkArea, 0, uintptr(unsafe.Pointer(&work)), 0)
	w, h := width, height
	x, y := 120, 80
	if ok != 0 && work.Right > work.Left && work.Bottom > work.Top {
		aw := int(work.Right - work.Left)
		ah := int(work.Bottom - work.Top)
		if w > aw-24 {
			w = aw - 24
		}
		if h > ah-24 {
			h = ah - 24
		}
		x = int(work.Left) + (aw-w)/2
		y = int(work.Top) + (ah-h)/2
	}
	procSetWindowPos.Call(hwnd, 0, uintptr(x), uintptr(y), uintptr(w), uintptr(h), swpNoZOrder)
}

func findWindowByTitle(class, title string) uintptr {
	c, err1 := syscall.UTF16PtrFromString(class)
	t, err2 := syscall.UTF16PtrFromString(title)
	if err1 != nil || err2 != nil {
		return 0
	}
	r1, _, _ := procFindWindowW.Call(uintptr(unsafe.Pointer(c)), uintptr(unsafe.Pointer(t)))
	return r1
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
	URL            string `json:"url"`
	Port           int    `json:"port"`
	PythonPID      int    `json:"python_pid"`
	UIPID          int    `json:"ui_pid,omitempty"`
	LauncherPID    int    `json:"launcher_pid"`
	Version        string `json:"version"`
	DataDir        string `json:"data_dir"`
	StartedAt      string `json:"started_at"`
	Launcher       string `json:"launcher"`
	UIShell        string `json:"ui_shell,omitempty"`
	WindowTitle    string `json:"window_title,omitempty"`
	AppUserModelID string `json:"app_user_model_id,omitempty"`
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

// shimMarkerPath marks runtime/chromium as an external-shim layout instead of a
// real bundled browser (so it is never launched as a UI window).
func shimMarkerPath(appDir string) string {
	return filepath.Join(appDir, "runtime", "chromium", ".mixfleet-shim")
}

// findBundledChromium returns a real Chromium/Chrome-for-Testing shipped with the app.
func findBundledChromium(appDir string) string {
	if fileExists(shimMarkerPath(appDir)) {
		return ""
	}
	for _, rel := range []string{
		filepath.Join("runtime", "chromium", "chromium-1208", "chrome-win64", "chrome.exe"),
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

// findEdge locates the system Microsoft Edge (present on Windows 10/11).
func findEdge() string {
	if v := strings.Trim(strings.TrimSpace(os.Getenv("MIXFLEET_EDGE")), `"`); v != "" && fileExists(v) {
		return v
	}
	for _, root := range []registry.Key{registry.LOCAL_MACHINE, registry.CURRENT_USER} {
		k, err := registry.OpenKey(root, `Software\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe`, registry.QUERY_VALUE)
		if err != nil {
			continue
		}
		val, _, verr := k.GetStringValue("")
		_ = k.Close()
		if verr == nil {
			val = strings.Trim(strings.TrimSpace(val), `"`)
			if fileExists(val) {
				return val
			}
		}
	}
	for _, base := range []string{os.Getenv("ProgramFiles(x86)"), os.Getenv("ProgramFiles"), os.Getenv("LOCALAPPDATA")} {
		if base == "" {
			continue
		}
		candidate := filepath.Join(base, "Microsoft", "Edge", "Application", "msedge.exe")
		if fileExists(candidate) {
			return candidate
		}
	}
	if p, err := exec.LookPath("msedge.exe"); err == nil {
		return p
	}
	return ""
}

func webview2Version() string {
	v, err := webviewloader.GetInstalledVersion()
	if err != nil {
		return ""
	}
	return strings.TrimSpace(v)
}

// prepareWebView2Env forwards optional extra browser flags to WebView2. In the
// non-interactive automation sandbox the runtime needs --no-sandbox to render;
// normal desktop launches keep the default sandbox.
func prepareWebView2Env() {
	if strings.TrimSpace(os.Getenv("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS")) != "" {
		return
	}
	args := strings.TrimSpace(os.Getenv("MIXFLEET_WEBVIEW2_BROWSER_ARGS"))
	if args == "" && os.Getenv("SANDBOX_CENTER_IPC_ADDRESS") != "" {
		args = "--no-sandbox"
	}
	if args != "" {
		_ = os.Setenv("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", args)
	}
}

type brandFile struct {
	ProjectName string `json:"project_name"`
	Tagline     string `json:"tagline"`
}

// windowTitleFor resolves the UI window title: env override > brand.json > built-in default.
func windowTitleFor(appDir string) string {
	if v := strings.TrimSpace(os.Getenv("MIXFLEET_WINDOW_TITLE")); v != "" {
		return v
	}
	if data, err := os.ReadFile(filepath.Join(appDir, "brand.json")); err == nil {
		var b brandFile
		if json.Unmarshal(data, &b) == nil {
			name := strings.TrimSpace(b.ProjectName)
			tag := strings.TrimSpace(b.Tagline)
			if name != "" && tag != "" {
				return name + " — " + tag
			}
			if name != "" {
				return name
			}
		}
	}
	return defaultWindowName
}

func appUserModelID() string {
	if v := strings.TrimSpace(os.Getenv("MIXFLEET_APP_USER_MODEL_ID")); v != "" {
		return v
	}
	return defaultAUMID
}

func browserArgs(url, profile string) []string {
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

// decideUIShell resolves which window shell to use and applies the documented
// fallback policy for missing WebView2 / Edge / bundled Chromium.
func decideUIShell(appDir string, log *logger) (string, string) {
	requested := strings.ToLower(strings.TrimSpace(os.Getenv("MIXFLEET_UI_SHELL")))
	if requested == "" {
		requested = "webview2"
	}
	switch requested {
	case "webview2", "edge", "chromium", "browser":
	default:
		log.printf("unknown MIXFLEET_UI_SHELL=%q; using webview2", requested)
		requested = "webview2"
	}
	switch requested {
	case "webview2":
		if v := webview2Version(); v != "" {
			return "webview2", "version=" + v
		}
		policy := strings.ToLower(strings.TrimSpace(os.Getenv("MIXFLEET_WEBVIEW2_MISSING")))
		log.printf("webview2 runtime not detected (MIXFLEET_WEBVIEW2_MISSING=%s)", policy)
		if policy == "prompt" {
			messageBox(appDisplayName,
				"未检测到 Microsoft Edge WebView2 运行时。\n\n将先用系统 Microsoft Edge 应用窗口打开 MixFleet 界面；\n如需原生窗口，请安装 WebView2 Evergreen Runtime：\nhttps://go.microsoft.com/fwlink/p/?LinkId=2124703",
				mbIconWarning|mbOK)
		}
		if edge := findEdge(); edge != "" {
			return "edge", "webview2-missing fallback=edge"
		}
		if c := findBundledChromium(appDir); c != "" {
			return "chromium", "webview2-missing fallback=chromium"
		}
		return "browser", "webview2-missing fallback=browser"
	case "edge":
		if edge := findEdge(); edge != "" {
			return "edge", edge
		}
		log.printf("edge requested but not found; trying webview2/chromium/browser")
		if v := webview2Version(); v != "" {
			return "webview2", "edge-missing fallback=webview2 " + v
		}
		if c := findBundledChromium(appDir); c != "" {
			return "chromium", "edge-missing fallback=chromium"
		}
		return "browser", "edge-missing fallback=browser"
	case "chromium":
		if c := findBundledChromium(appDir); c != "" {
			return "chromium", c
		}
		log.printf("chromium requested but not bundled; trying webview2/edge/browser")
		if v := webview2Version(); v != "" {
			return "webview2", "chromium-missing fallback=webview2 " + v
		}
		if edge := findEdge(); edge != "" {
			return "edge", "chromium-missing fallback=edge"
		}
		return "browser", "chromium-missing fallback=browser"
	default:
		return "browser", "requested"
	}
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
	skipDirs := map[string]bool{"work": true, "chromium-profile": true, "logs": true, "run": true, "webview2-profile": true, "edge-profile": true}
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
			"source":      legacy,
			"migrated_at": time.Now().Format(time.RFC3339),
			"files":       files,
			"bytes":       total,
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

// webview2ChildPIDs lists direct msedgewebview2.exe children of this launcher
// (the root WebView2 browser process; helpers are its descendants).
func webview2ChildPIDs() []int {
	snap, err := windows.CreateToolhelp32Snapshot(windows.TH32CS_SNAPPROCESS, 0)
	if err != nil {
		return nil
	}
	defer windows.CloseHandle(snap)
	var pids []int
	var entry windows.ProcessEntry32
	entry.Size = uint32(unsafe.Sizeof(entry))
	for err := windows.Process32First(snap, &entry); err == nil; err = windows.Process32Next(snap, &entry) {
		name := windows.UTF16ToString(entry.ExeFile[:])
		if entry.ParentProcessID == uint32(os.Getpid()) && strings.EqualFold(name, "msedgewebview2.exe") {
			pids = append(pids, int(entry.ProcessID))
		}
	}
	return pids
}

// reapWebView2Children gives the WebView2 runtime a short moment to shut its
// browser process tree down after the window closes, then terminates it so the
// launcher never leaves msedgewebview2.exe behind.
func reapWebView2Children(log *logger) {
	pids := webview2ChildPIDs()
	if len(pids) == 0 {
		return
	}
	deadline := time.Now().Add(1200 * time.Millisecond)
	for time.Now().Before(deadline) {
		time.Sleep(80 * time.Millisecond)
		pids = webview2ChildPIDs()
		if len(pids) == 0 {
			return
		}
	}
	for _, pid := range pids {
		log.printf("webview2 child still running after window close; terminating pid=%d", pid)
		killTreeFallback(pid)
	}
	for i := 0; i < 15; i++ {
		if len(webview2ChildPIDs()) == 0 {
			break
		}
		time.Sleep(80 * time.Millisecond)
	}
}

// ---------------------------------------------------------------------------- WebView2 shell

type webviewUI struct {
	exe    string
	url    string
	title  string
	log    *logger
	hwnd   uintptr
	exited chan struct{}
}

// startWebView2UI creates the native window on a dedicated locked OS thread and
// runs its message loop there. It returns (nil, false) when WebView2 could not
// be initialized so the caller can fall back to another shell.
func startWebView2UI(exe, url, dataDir, title string, log *logger) (*webviewUI, bool) {
	ui := &webviewUI{exe: exe, url: url, title: title, log: log, exited: make(chan struct{})}
	created := make(chan bool, 1)
	go func() {
		runtime.LockOSThread()
		defer runtime.UnlockOSThread()
		profile := filepath.Join(dataDir, "webview2-profile")
		_ = os.MkdirAll(profile, 0o755)
		w := webview2.NewWithOptions(webview2.WebViewOptions{
			Debug:    false,
			DataPath: profile,
			WindowOptions: webview2.WindowOptions{
				Title:  title,
				Width:  uiWindowWidth,
				Height: uiWindowHeight,
				Center: true,
				IconId: 1,
			},
		})
		if w == nil {
			// The library may have created and shown the window before Embed failed;
			// destroy it on this (owning) thread so nothing blank is left behind.
			if hw := findWindowByTitle("webview", title); hw != 0 {
				procDestroyWindow.Call(hw)
			}
			log.printf("webview2 init failed (profile=%s)", profile)
			created <- false
			close(ui.exited)
			return
		}
		hwnd := uintptr(w.Window())
		ui.hwnd = hwnd
		if !setWindowIcons(hwnd, exe) {
			log.printf("webview2: icon resource not applied")
		}
		styleWindow(hwnd, uiWindowWidth, uiWindowHeight)
		w.Navigate(url)
		log.printf("webview2 window created hwnd=0x%x profile=%s url=%s", hwnd, profile, url)
		created <- true
		w.Run()
		log.printf("webview2 window closed")
		close(ui.exited)
	}()
	if !<-created {
		return nil, false
	}
	return ui, true
}

func waitExited(ch <-chan struct{}, timeout time.Duration) bool {
	select {
	case <-ch:
		return true
	case <-time.After(timeout):
		return false
	}
}

// waitForWebView2 waits for user close, --quit, python exit or an activation request.
func waitForWebView2(w *webviewUI, quitEvent, pyHandle, activateEvent syscall.Handle, log *logger) string {
	handles := make([]syscall.Handle, 0, 3)
	names := make([]string, 0, 3)
	if quitEvent != 0 {
		handles = append(handles, quitEvent)
		names = append(names, "quit")
	}
	if pyHandle != 0 {
		handles = append(handles, pyHandle)
		names = append(names, "python")
	}
	if activateEvent != 0 {
		handles = append(handles, activateEvent)
		names = append(names, "activate")
	}
	for {
		select {
		case <-w.exited:
			return "ui-closed"
		default:
		}
		idx := waitAny(handles, 80)
		if idx < 0 {
			continue
		}
		switch names[idx] {
		case "activate":
			log.printf("activate request: restoring webview2 window")
			showAndForeground(w.hwnd)
		case "quit":
			log.printf("quit signal received while webview2 ui open; closing window")
			postWindowClose(w.hwnd)
			if !waitExited(w.exited, 4*time.Second) {
				log.printf("webview2 window did not close within 4s after quit")
			}
			return "quit-signal"
		case "python":
			log.printf("python exited while webview2 ui open; closing window")
			postWindowClose(w.hwnd)
			if !waitExited(w.exited, 4*time.Second) {
				log.printf("webview2 window did not close within 4s after python exit")
			}
			return "python-exited"
		}
	}
}

// launchExternalUI opens the app window using a system Edge / bundled Chromium
// `--app` window, falling back to the default browser. Returns the child handle
// (0 when the shell ran in-process via the default browser) and the shell used.
func launchExternalUI(shell, appDir, dataDir, url string, log *logger) (syscall.Handle, int, string) {
	var exe, profile, label string
	switch shell {
	case "chromium":
		exe = findBundledChromium(appDir)
		profile = filepath.Join(dataDir, "chromium-profile")
		label = "chromium"
	case "edge":
		exe = findEdge()
		profile = filepath.Join(dataDir, "edge-profile")
		label = "edge"
	}
	if exe != "" {
		_ = os.MkdirAll(profile, 0o755)
		cmd := exec.Command(exe, browserArgs(url, profile)...)
		cmd.Dir = appDir
		tUI := time.Now()
		if err := cmd.Start(); err == nil {
			h, oerr := openOwnedProcess(cmd.Process.Pid)
			if oerr != nil {
				log.printf("warning: cannot open ui process handle: %v", oerr)
				h = 0
			}
			go func() { _ = cmd.Wait() }()
			log.printf("ui started shell=%s pid=%d exe=%s launch_ms=%d", label, cmd.Process.Pid, exe, time.Since(tUI).Milliseconds())
			return h, cmd.Process.Pid, label
		} else {
			log.printf("ui shell=%s start failed: %v", label, err)
		}
	}
	_ = exec.Command("rundll32", "url.dll,FileProtocolHandler", url).Start()
	log.printf("ui fallback: default browser")
	return 0, 0, "browser"
}

// reopenWindow is used by a second launch to re-open the UI when the running
// instance has no WebView2 activation event (edge/chromium/browser shell).
func reopenWindow(appDir, dataDir, url string) {
	shell := strings.ToLower(strings.TrimSpace(os.Getenv("MIXFLEET_UI_SHELL")))
	if shell == "" {
		shell = "edge"
	}
	if shell == "chromium" || shell == "browser" {
		launchExternalUI(shell, appDir, dataDir, url, &logger{})
		return
	}
	// default / edge / webview2 fallback: prefer edge, then chromium, else default browser
	if edge := findEdge(); edge != "" {
		launchExternalUI("edge", appDir, dataDir, url, &logger{})
		return
	}
	if c := findBundledChromium(appDir); c != "" {
		launchExternalUI("chromium", appDir, dataDir, url, &logger{})
		return
	}
	launchExternalUI("browser", appDir, dataDir, url, &logger{})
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

	aumid := appUserModelID()
	setProcessIdentity(aumid)

	mutex, alreadyRunning, err := createMutex(mutexName)
	if err != nil {
		messageBox(appDisplayName, "无法创建单实例锁："+err.Error(), mbIconError)
		return 1
	}
	if alreadyRunning {
		rt := readRuntimeInfo(runtimePath)
		if rt != nil && healthOK(rt.URL) {
			if !opts.noWindow {
				if signalActivate() {
					return 0
				}
				reopenWindow(appDir, dataDir, rt.URL)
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

	// ------------------------------------------------------------------ UI window
	uiTitle := windowTitleFor(appDir)
	var uiHandle syscall.Handle
	var wv *webviewUI
	var reason string

	if !opts.noWindow {
		prepareWebView2Env()
		shell, detail := decideUIShell(appDir, log)
		log.printf("ui shell=%s (%s) title=%q aumid=%s", shell, detail, uiTitle, aumid)

		if shell == "webview2" {
			activateEvent := createEvent(activateEventName, false)
			if activateEvent != 0 {
				defer syscall.CloseHandle(activateEvent)
			}
			if w, ok := startWebView2UI(exePath, ready.URL, dataDir, uiTitle, log); ok {
				wv = w
				rt.UIPID = os.Getpid()
				rt.UIShell = "webview2"
				rt.WindowTitle = uiTitle
				rt.AppUserModelID = aumid
				_ = writeJSONAtomic(runtimePath, rt)
				reason = waitForWebView2(wv, quitEvent, pyHandle, activateEvent, log)
			} else {
				log.printf("webview2 creation failed; falling back to edge/chromium/browser shell")
				if findEdge() != "" {
					shell = "edge"
				} else if findBundledChromium(appDir) != "" {
					shell = "chromium"
				} else {
					shell = "browser"
				}
			}
		}

		if wv == nil {
			h, uiPID, used := launchExternalUI(shell, appDir, dataDir, ready.URL, log)
			uiHandle = h
			if uiHandle != 0 && jobAssigned {
				if aerr := job.add(uiHandle); aerr != nil {
					log.printf("warning: cannot assign ui to job: %v", aerr)
				}
			}
			rt.UIPID = uiPID
			rt.UIShell = used
			if used != "browser" {
				rt.WindowTitle = uiTitle
			}
			_ = writeJSONAtomic(runtimePath, rt)
		}
	}

	// Wait for: quit signal / python exit / UI window closed (external shells + --no-window).
	if wv == nil {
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
		reason = "unknown"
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
	}
	log.printf("shutdown reason=%s uptime_ms=%d ui_shell=%s", reason, time.Since(started).Milliseconds(), rt.UIShell)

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
	reapWebView2Children(log)
	_ = os.Remove(runtimePath)
	_ = os.Remove(readyPath)
	log.printf("launcher exit code=%d total_ms=%d logs=%s", exitCode, time.Since(started).Milliseconds(), filepath.Join(logsDir, "launcher.log"))
	return exitCode
}

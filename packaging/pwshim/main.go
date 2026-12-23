// pwshim: Playwright "chromium" executable shim that launches the system browser
// (Chrome/Edge) with the same command line and inherited stdio handles.
//
// Packaged as runtime/chromium/chromium-1208/chrome-win64/chrome.exe so that
// social-auto-upload (patchright channel="chromium") reuses the browser already
// installed on the machine instead of shipping a second Chromium (~400 MB).
// Override the browser with MIXFLEET_SYSTEM_BROWSER=<path to chrome.exe/msedge.exe>;
// logging goes to MIXFLEET_PWSHIM_LOG when set.
package main

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"unsafe"

	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"
)

func regAppPath(exe string) string {
	for _, root := range []registry.Key{registry.LOCAL_MACHINE, registry.CURRENT_USER} {
		k, err := registry.OpenKey(root, `Software\Microsoft\Windows\CurrentVersion\App Paths\`+exe, registry.QUERY_VALUE)
		if err != nil {
			continue
		}
		v, _, err := k.GetStringValue("")
		k.Close()
		if err == nil {
			v = strings.Trim(strings.TrimSpace(v), `"`)
			if st, e := os.Stat(v); e == nil && !st.IsDir() {
				return v
			}
		}
	}
	return ""
}

func resolveBrowser() string {
	for _, env := range []string{"MIXFLEET_SAU_BROWSER", "MIXFLEET_SYSTEM_BROWSER"} {
		if v := strings.Trim(strings.TrimSpace(os.Getenv(env)), `"`); v != "" {
			if st, e := os.Stat(v); e == nil && !st.IsDir() {
				return v
			}
		}
	}
	if p := regAppPath("chrome.exe"); p != "" {
		return p
	}
	if p := regAppPath("msedge.exe"); p != "" {
		return p
	}
	for _, base := range []string{os.Getenv("ProgramFiles"), os.Getenv("ProgramFiles(x86)"), os.Getenv("LOCALAPPDATA")} {
		if base == "" {
			continue
		}
		for _, rel := range []string{
			`Google\Chrome\Application\chrome.exe`,
			`Microsoft\Edge\Application\msedge.exe`,
		} {
			p := filepath.Join(base, rel)
			if st, e := os.Stat(p); e == nil && !st.IsDir() {
				return p
			}
		}
	}
	if p, err := exec.LookPath("msedge.exe"); err == nil {
		return p
	}
	return ""
}

func shimLogPath() string {
	if lp := strings.TrimSpace(os.Getenv("MIXFLEET_PWSHIM_LOG")); lp != "" {
		return lp
	}
	return strings.TrimSpace(os.Getenv("PWSHIM_LOG"))
}

func main() {
	browser := resolveBrowser()
	if browser == "" {
		fmt.Fprintln(os.Stderr, "pwshim: no system Chrome/Edge found")
		os.Exit(127)
	}
	args := make([]string, 0, len(os.Args))
	args = append(args, syscallEscape(browser))
	for _, a := range os.Args[1:] {
		args = append(args, syscallEscape(a))
	}
	cmdline, _ := windows.UTF16PtrFromString(strings.Join(args, " "))
	// Recover the CRT fd table (fd 3/4 used by --remote-debugging-pipe) that Node/libuv
	// passed to us via STARTUPINFO.lpReserved2 and forward it to the real browser.
	k32 := windows.NewLazySystemDLL("kernel32.dll")
	procGetStartupInfoW := k32.NewProc("GetStartupInfoW")
	procCreateProcessW := k32.NewProc("CreateProcessW")
	var own startupInfoW
	own.Cb = uint32(unsafe.Sizeof(own))
	procGetStartupInfoW.Call(uintptr(unsafe.Pointer(&own)))
	var si startupInfoW
	si.Cb = uint32(unsafe.Sizeof(si))
	si.DwFlags = 0x00000100 // STARTF_USESTDHANDLES
	si.HStdInput = uintptr(windows.Handle(os.Stdin.Fd()))
	si.HStdOutput = uintptr(windows.Handle(os.Stdout.Fd()))
	si.HStdErr = uintptr(windows.Handle(os.Stderr.Fd()))
	si.CbReserved2 = own.CbReserved2
	si.LpReserved2 = own.LpReserved2
	if lp := shimLogPath(); lp != "" {
		if f, err := os.OpenFile(lp, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644); err == nil {
			fmt.Fprintf(f, "reserved2=%d ptr=%v\n", own.CbReserved2, own.LpReserved2)
			f.Close()
		}
	}
	var pi processInfoW
	r1, _, e1 := procCreateProcessW.Call(0, uintptr(unsafe.Pointer(cmdline)), 0, 0, 1, 0, 0, 0, uintptr(unsafe.Pointer(&si)), uintptr(unsafe.Pointer(&pi)))
	if r1 == 0 {
		fmt.Fprintf(os.Stderr, "pwshim: CreateProcess failed: %v\n", e1)
		os.Exit(126)
	}
	piProcess := windows.Handle(pi.Process)
	piThread := windows.Handle(pi.Thread)
	_ = piThread
	// Put the child in a kill-on-close job so killing the shim reaps the browser tree.
	if job, err := windows.CreateJobObject(nil, nil); err == nil {
		info := windows.JOBOBJECT_EXTENDED_LIMIT_INFORMATION{}
		info.BasicLimitInformation.LimitFlags = windows.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
		_, _ = windows.SetInformationJobObject(job, windows.JobObjectExtendedLimitInformation, uintptr(unsafe.Pointer(&info)), uint32(unsafe.Sizeof(info)))
		_ = windows.AssignProcessToJobObject(job, piProcess)
		defer windows.CloseHandle(job)
	}
	windows.WaitForSingleObject(piProcess, windows.INFINITE)
	var code uint32
	_ = windows.GetExitCodeProcess(piProcess, &code)
	// write log if requested
	if lp := shimLogPath(); lp != "" {
		if f, err := os.OpenFile(lp, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644); err == nil {
			fmt.Fprintf(f, "browser=%s exit=%d args=%s\n", browser, code, strings.Join(os.Args[1:], " "))
			f.Close()
		}
	}
	os.Exit(int(code))
}

type startupInfoW struct {
	Cb            uint32
	LpReserved    uintptr
	LpDesktop     uintptr
	LpTitle       uintptr
	DwX           uint32
	DwY           uint32
	DwXSize       uint32
	DwYSize       uint32
	DwXCountChars uint32
	DwYCountChars uint32
	DwFillAttr    uint32
	DwFlags       uint32
	WShowWindow   uint16
	CbReserved2   uint16
	LpReserved2   uintptr
	HStdInput     uintptr
	HStdOutput    uintptr
	HStdErr      uintptr
}

type processInfoW struct {
	Process   uintptr
	Thread    uintptr
	ProcessId uint32
	ThreadId  uint32
}

func syscallEscape(s string) string {
	// Windows command-line quoting (same rules as syscall.EscapeArg).
	if s == "" {
		return `""`
	}
	if !strings.ContainsAny(s, " \t\n\v\"") {
		return s
	}
	var b strings.Builder
	b.WriteByte('"')
	slashes := 0
	for i := 0; i < len(s); i++ {
		c := s[i]
		if c == '\\' {
			slashes++
		} else if c == '"' {
			for ; slashes > 0; slashes-- {
				b.WriteString(`\\`)
			}
			b.WriteString(`\"`)
		} else {
			for ; slashes > 0; slashes-- {
				b.WriteByte('\\')
			}
			b.WriteByte(c)
		}
	}
	for ; slashes > 0; slashes-- {
		b.WriteString(`\\`)
	}
	b.WriteByte('"')
	return b.String()
}

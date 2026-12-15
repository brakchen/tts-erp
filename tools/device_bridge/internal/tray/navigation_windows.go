package tray

import (
	"encoding/base64"
	"github.com/wailsapp/go-webview2/pkg/edge"
	"golang.org/x/sys/windows"
	"unsafe"
)

// ABI from ICoreWebView2 in github.com/wailsapp/go-webview2 v1.0.23 (MIT).
// The generated webview2 package initializes unsupported callbacks on Go 1.27.
// Use the edge package and only the two event slots missing from its public API.
type guard struct{ table *[4]edge.ComProc }
type args struct{ table *[9]edge.ComProc }

func keep(*guard) uintptr                                      { return 1 }
func guardInterface(_ *guard, _ uintptr, out *uintptr) uintptr { *out = 0; return 0x80004002 }

// NavigateToString reports the encoded document at NavigationStarting,
// but WebMessageReceived reports about:blank. Never trust arbitrary data URLs.
var embeddedURI = "data:text/html;charset=utf-8;base64," + base64.StdEncoding.EncodeToString([]byte(page))

func allowedNavigation(uri string) bool { return trusted(uri) || uri == embeddedURI }

func preventExternal(_ *guard, _ uintptr, a *args) uintptr {
	var uri *uint16
	ptr := uintptr(unsafe.Pointer(a))
	hr, _, _ := a.table[3].Call(ptr, uintptr(unsafe.Pointer(&uri)))
	if uri != nil {
		defer windows.CoTaskMemFree(unsafe.Pointer(uri))
	}
	if hr != 0 || uri == nil || !allowedNavigation(windows.UTF16PtrToString(uri)) {
		a.table[8].Call(ptr, 1)
	}
	return 0
}
func preventPopup(_ *guard, _ uintptr, a *args) uintptr {
	a.table[6].Call(uintptr(unsafe.Pointer(a)), 1)
	return 0
}
func handler(fn any) *guard {
	return &guard{&[4]edge.ComProc{edge.NewComProc(guardInterface), edge.NewComProc(keep), edge.NewComProc(keep), edge.NewComProc(fn)}}
}

var navigation = handler(preventExternal)
var popup = handler(preventPopup)

func restrictNavigation(core *edge.ICoreWebView2) bool {
	table := *(**[45]edge.ComProc)(unsafe.Pointer(core))
	var token edge.EventRegistrationToken
	for index, h := range map[int]*guard{7: navigation, 44: popup} {
		hr, _, _ := table[index].Call(uintptr(unsafe.Pointer(core)), uintptr(unsafe.Pointer(h)), uintptr(unsafe.Pointer(&token)))
		if hr != 0 {
			return false
		}
	}
	return true
}

// Pearnly: is what is on the clipboard marked by the program that copied it as not to be kept anywhere (a password)?
//   clipboard_marks.exe <clipboard sequence number>   answers with its exit code: 10 no marks, 11 marked, 12 cannot tell
// A program of its own, started by the remote control service as the signed-in user: Windows does not show a SYSTEM process the
// formats programs name themselves, and CC-Remote-Control.exe asks for administrator rights, so it cannot be started for this (D-196).
#include <windows.h>
#include <wchar.h>

namespace {
constexpr int kClear = 10, kConcealed = 11, kUnsure = 12;

// These two hold a number: 0 means no. One that cannot be read counts as no.
bool SaysYes(HANDLE held) {
  if (!held) return false;
  const SIZE_T size = GlobalSize(held);
  const void* at = size ? GlobalLock(held) : nullptr;
  if (!at) return false;
  const bool yes = size >= sizeof(DWORD) ? *static_cast<const DWORD*>(at) != 0 : *static_cast<const BYTE*>(at) != 0;
  GlobalUnlock(held);
  return yes;
}

int Look() {
  const int all = CountClipboardFormats();
  int seen = 0;
  bool text = false;
  UINT format = 0;
  for (;;) {
    SetLastError(ERROR_SUCCESS);
    format = EnumClipboardFormats(format);
    // Windows can end the list early without an error: "no marks" only when everything there was seen, the text included.
    if (!format) return GetLastError() == ERROR_SUCCESS && text && seen >= all ? kClear : kUnsure;
    ++seen;
    if (format == CF_TEXT || format == CF_UNICODETEXT) text = true;
    if (format < 0xC000) continue;  // a standard format, without a name
    wchar_t name[256];
    if (!GetClipboardFormatNameW(format, name, 256)) return kUnsure;
    if (!_wcsicmp(name, L"ExcludeClipboardContentFromMonitorProcessing") || !_wcsicmp(name, L"Clipboard Viewer Ignore")) return kConcealed;
    if ((!_wcsicmp(name, L"CanIncludeInClipboardHistory") || !_wcsicmp(name, L"CanUploadToCloudClipboard")) &&
        !SaysYes(GetClipboardData(format)))
      return kConcealed;
  }
}
}  // namespace

int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR asked, int) {
  wchar_t* end = nullptr;
  const DWORD sequence = wcstoul(asked, &end, 10);
  if (end == asked || *end || !sequence || GetClipboardSequenceNumber() != sequence) return kUnsure;
  for (int tries = 0; !OpenClipboard(nullptr); ++tries) {
    if (tries >= 20) return kUnsure;
    Sleep(25);
  }
  const int found = Look();
  CloseClipboard();
  return GetClipboardSequenceNumber() == sequence ? found : kUnsure;
}

/* A small Unicode host for the private MSYS2 runtime. Keep one process per
 * app, with an actual console only for tokenlens-cli.exe. */
#define _WIN32_WINNT 0x0A00
#include <windows.h>
#include <stdio.h>
#include <wchar.h>

static int fail(const wchar_t *message) {
#ifdef DESKTOP
    MessageBoxW(NULL, message, L"TokenLens", MB_OK | MB_ICONERROR);
#else
    fwprintf(stderr, L"TokenLens: %ls\n", message);
#endif
    return 1;
}

int wmain(int argc, wchar_t **argv) {
    static wchar_t root[32768], bin[32768], script[32768], library[32768];
    DWORD size = GetModuleFileNameW(NULL, root, ARRAYSIZE(root));
    if (!size || size >= ARRAYSIZE(root) - 64 || !wcsrchr(root, L'\\'))
        return fail(L"Cannot locate the application folder.");
    *wcsrchr(root, L'\\') = 0;
    swprintf(bin, ARRAYSIZE(bin), L"%ls\\runtime\\bin", root);
    swprintf(library, ARRAYSIZE(library), L"%ls\\libpython3.14.dll", bin);
    swprintf(script, ARRAYSIZE(script), L"%ls\\start.py", root);
    if (!SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_USER_DIRS | LOAD_LIBRARY_SEARCH_SYSTEM32) ||
        !AddDllDirectory(bin))
        return fail(L"Cannot set up the Windows runtime.");
    HMODULE python = LoadLibraryExW(library, NULL, LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
    typedef int (__cdecl *Main)(int, wchar_t **);
    Main run = python ? (Main)(void *)GetProcAddress(python, "Py_Main") : NULL;
    if (!run || GetFileAttributesW(script) == INVALID_FILE_ATTRIBUTES)
        return fail(L"TokenLens files are missing. Extract the complete ZIP or reinstall TokenLens.");

    /* Ignore system Python installations and never write into the app folder. */
    wchar_t **args = calloc(argc + 8, sizeof(*args));
    if (!args) return fail(L"Out of memory.");
    int n = 0;
    args[n++] = argv[0];
    args[n++] = L"-I";
    args[n++] = L"-B";
    args[n++] = L"-X";
    args[n++] = L"utf8";
    args[n++] = script;
#ifdef DESKTOP
    if (argc == 1 || argv[1][0] == L'-') args[n++] = L"dashboard";
#endif
    for (int i = 1; i < argc; ++i) args[n++] = argv[i];
    int status = run(n, args);
    free(args);
#ifdef DESKTOP
    if (status) return fail(L"Could not open TokenLens. For details, run tokenlens-cli.exe dashboard from the application folder.");
#endif
    return status;
}

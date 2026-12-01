"""The guest user domain has a login and default keychain, as on macOS.

macOS creates ~/Library/Keychains/login.keychain-db at the first login and
unlocks it at every login. A Darling guest has no login session, so
patches/security.patch prepares the login keychain on first use. These checks
read the patched source and run the real StorageManager function against
inert C++ stand-ins; they never start Darling or touch a keychain.
"""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import test_runtime_compatibility as sources
from test_runtime_compatibility import function

STORAGE = 'OSX/libsecurity_keychain/lib/StorageManager.cpp'
HEADER = 'OSX/libsecurity_keychain/lib/StorageManager.h'
PREPARE = 'StorageManager::darlingPrepareLoginKeychain'


def definition(source, header):
    """Return the function whose definition starts at the line `header`."""
    start = re.search(r'^' + re.escape(header) + r'\s*\{', source, re.M)
    if start is None:
        raise AssertionError('no definition: ' + header)
    depth, end = 1, source.index('{', start.start()) + 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[start.start():end] + '\n'

# Stand-ins for the Security types the function uses. The function body is the
# patched source, unchanged; system calls resolve to the static members below.
HARNESS = r'''
#include <cassert>
#include <cerrno>
#include <climits>
#include <cstdio>
#include <cstring>
#include <memory>
#include <string>
#include <vector>
#include <pwd.h>
#include <sys/stat.h>
#include <sys/types.h>

typedef unsigned int UInt32;
typedef unsigned int uint32;
typedef int OSStatus;
enum { kSecPreferencesDomainUser = 0, kSecPreferencesDomainSystem = 1 };
typedef int SecPreferencesDomain;
enum { kSecUnlockStateStatus = 1, kSecReadPermStatus = 2, kSecWritePermStatus = 4 };
static bool gServerMode = false;
#define secnotice(...) ((void)0)

struct CommonError { virtual OSStatus osStatus() const { return -1; } virtual ~CommonError() {} };
struct CssmData {
    CssmData(void *data, size_t length) : length(length) { (void)data; }
    size_t length;
};

struct World {
    std::vector<std::string> events;
    bool loginExists = false, locked = true, defaultPref = false, existsThrows = false;
    bool rootSession = false, wrongPassword = false;
    uid_t euid = 501, homeOwner = 501;
    std::string home = "/Users/tester";
    int mkdirs = 0;
    mode_t mkdirMode = 0;
} world;

struct KeychainImpl {
    std::string path;
    bool exists() {
        if (world.existsThrows) throw CommonError();
        world.events.push_back("exists " + path);
        return world.loginExists;
    }
    void create(UInt32 length, const void *password) {
        assert(length == 0 && password != nullptr);
        world.events.push_back("create " + path);
        world.loginExists = true;
        world.locked = false;
    }
    void setSettings(uint32 timeout, bool lockOnSleep) {
        assert(timeout == INT_MAX && !lockOnSleep);
        world.events.push_back("settings");
    }
    UInt32 status() const {
        return (world.locked ? 0 : kSecUnlockStateStatus | kSecWritePermStatus) | kSecReadPermStatus;
    }
    void unlock(const CssmData &password) {
        assert(password.length == 0);
        world.events.push_back("unlock");
        if (world.wrongPassword) throw CommonError();
        world.locked = false;
    }
};
struct Keychain {
    std::shared_ptr<KeychainImpl> impl;
    KeychainImpl *operator->() const { return impl.get(); }
};
struct DLDbIdentifier {
    std::string name;
    explicit operator bool() const { return !name.empty(); }
    const char *dbName() const { return name.c_str(); }
};
struct DLDbListCFPref {
    bool revert(bool) { return false; }
    DLDbIdentifier loginDLDbIdentifier() { return {world.home + "/Library/Keychains/login.keychain"}; }
    DLDbIdentifier defaultDLDbIdentifier() {
        if (world.defaultPref) return {"/Users/tester/Library/Keychains/other.keychain"};
        return {world.loginExists ? world.home + "/Library/Keychains/login.keychain" : ""};
    }
};

struct StorageManager {
    bool mDarlingLoginPrepared = false;
    SecPreferencesDomain mDomain = kSecPreferencesDomainUser;
    DLDbListCFPref mSavedList;

    void darlingPrepareLoginKeychain();
    static bool pathInHomeLibraryKeychains(const std::string &path) {
        return path.rfind("/Users/", 0) == 0 && path.find("/Library/Keychains/") != std::string::npos;
    }
    Keychain keychain(const DLDbIdentifier &id) {
        return {std::make_shared<KeychainImpl>(KeychainImpl{id.name + "-db"})};
    }
    Keychain makeKeychain(const DLDbIdentifier &id, bool add, bool isReset) {
        assert(!add && isReset);
        world.events.push_back("make");
        return {std::make_shared<KeychainImpl>(KeychainImpl{id.name + "-db"})};
    }
    void loginKeychain(Keychain) { world.events.push_back("login-pref"); }
    static SecPreferencesDomain defaultPreferenceDomain() {
        return world.rootSession ? kSecPreferencesDomainSystem : kSecPreferencesDomainUser;
    }
    static uid_t geteuid() { return world.euid; }
    static int getpwuid_r(uid_t uid, struct passwd *pwd, char *buffer, size_t size, struct passwd **out) {
        assert(uid == world.euid);
        std::snprintf(buffer, size, "%s", world.home.c_str());
        std::memset(pwd, 0, sizeof(*pwd));
        pwd->pw_dir = buffer;
        *out = pwd;
        return 0;
    }
    static int stat(const char *path, struct stat *info) {
        assert(world.home == path);
        std::memset(info, 0, sizeof(*info));
        info->st_mode = S_IFDIR | 0755;
        info->st_uid = world.homeOwner;
        return 0;
    }
    static int mkdir(const char *path, mode_t mode) {
        assert(world.home + "/Library/Keychains" == path);
        world.mkdirs++;
        world.mkdirMode = mode;
        return 0;
    }
};

@BODY@

static std::string run() {
    world.events.clear();
    StorageManager manager;
    manager.darlingPrepareLoginKeychain();
    manager.darlingPrepareLoginKeychain();  // once per process
    std::string joined;
    for (const auto &event : world.events) joined += event + ";";
    return joined;
}

int main() {
    const std::string login = "exists /Users/tester/Library/Keychains/login.keychain-db;";
    // First use: no login keychain and no default keychain preference.
    world = World();
    assert(run() == login + "make;create /Users/tester/Library/Keychains/login.keychain-db;"
                    "login-pref;settings;unlock;");
    assert(world.mkdirs == 1 && world.mkdirMode == 0700 && world.loginExists && !world.locked);
    // A later process finds the login keychain locked (a new securityd session).
    world.locked = true;
    assert(run() == login + "unlock;" && !world.locked);
    // Already unlocked: nothing to do.
    assert(run() == login);
    // A password the user changed: the unlock fails quietly and the keychain stays locked.
    world.locked = true; world.wrongPassword = true;
    assert(run() == login + "unlock;" && world.locked);
    // A default keychain the user chose is kept; no login keychain is created.
    world = World(); world.defaultPref = true;
    assert(run() == login && world.mkdirs == 0 && !world.loginExists);
    // Root, a root session, service accounts and foreign homes are left alone.
    world = World(); world.euid = 0; world.homeOwner = 0;
    assert(run().empty());
    world = World(); world.rootSession = true;
    assert(run().empty());
    world = World(); world.home = "/var/empty";
    assert(run().empty());
    world = World(); world.home = "/Users/tester/nested";
    assert(run().empty());
    world = World(); world.homeOwner = 502;
    assert(run().empty());
    gServerMode = true; world = World();
    assert(run().empty());
    gServerMode = false;
    // Errors never escape to the caller.
    world = World(); world.existsThrows = true;
    assert(run().empty());
    std::puts("ok");
    return 0;
}
'''


@unittest.skipUnless(shutil.which('patch'), 'patch required')
class KeychainParity(unittest.TestCase):
    patched = sources.CompatibilityChecks.patched

    def storage(self):
        return self.patched('security', STORAGE)

    def test_prepare_runs_before_default_login_and_search_list_lookups(self):
        source = self.storage()
        call = '#if defined(DARLING)\n{indent}darlingPrepareLoginKeychain();\n#endif\n'
        default = definition(source, 'StorageManager::defaultKeychain()')
        self.assertIn('StLock<Mutex>_(mMutex);\n' + call.format(indent='\t'), default)
        login = definition(source, 'StorageManager::loginKeychain()')
        self.assertIn('StLock<Mutex>_(mMutex);\n' + call.format(indent='\t'), login)
        search = source.split('StorageManager::getSearchList(KeychainList &keychainList)', 1)[1]
        search = search.split('\nStorageManager::', 1)[0]
        self.assertLess(search.index('darlingPrepareLoginKeychain();'),
                        search.index('mSavedList.revert(false);'))
        self.assertLess(search.index('if (gServerMode)'), search.index('darlingPrepareLoginKeychain();'))
        domain = source.split('StorageManager::getSearchList(SecPreferencesDomain domain', 1)[1]
        domain = domain.split('\nvoid StorageManager::', 1)[0]
        user = domain.split('else if (domain == mDomain)', 1)[1].split('else', 1)[0]
        self.assertIn('darlingPrepareLoginKeychain();', user)
        # Only the current user's domain prepares a login keychain.
        self.assertNotIn('darlingPrepareLoginKeychain', domain.split('else if (domain == mDomain)', 1)[0])

    def test_prepare_is_declared_for_darling_only(self):
        header = self.patched('security', HEADER)
        self.assertRegex(header, r'#if defined\(DARLING\)\n[^#]*void darlingPrepareLoginKeychain\(\);\n'
                                 r'\s*bool mDarlingLoginPrepared;\n#endif')
        source = self.storage()
        self.assertIn('#if defined(DARLING)\n\t, mDarlingLoginPrepared(false)\n#endif', source)
        definition = source.index('void StorageManager::darlingPrepareLoginKeychain()')
        self.assertEqual(source.rfind('#if defined(DARLING)', 0, definition),
                         source.rfind('#if', 0, definition))

    def test_login_keychain_is_created_like_storage_manager_login(self):
        body = function(self.storage(), PREPARE)
        # The guard flag is set before any work, so nested lookups never recurse.
        self.assertLess(body.index('mDarlingLoginPrepared = true;'), body.index('keychain(loginId)'))
        # A new login keychain is a .keychain-db file, created as StorageManager::login() does.
        self.assertIn('makeKeychain(loginId, false, true)', body)
        self.assertIn('login->create(0, "");', body)
        self.assertIn('loginKeychain(login);', body)
        self.assertIn('login->setSettings(INT_MAX, false);', body)
        self.assertIn('mkdir(folder.c_str(), 0700)', body)
        self.assertNotRegex(body, r'\bthrow\b')

    @unittest.skipUnless(shutil.which('c++'), 'C++ compiler required')
    def test_prepare_behaviour(self):
        body = function(self.storage(), PREPARE)
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'check.cpp'
            source.write_text(HARNESS.replace('@BODY@', body))
            binary = Path(folder) / 'check'
            build = subprocess.run(['c++', '-std=c++14', '-O0', '-Wall', '-Wno-unused-function',
                                    str(source), '-o', str(binary)], capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), 'ok')

    def test_data_protection_store_and_secure_enclave_are_unchanged(self):
        items = self.patched('security', 'OSX/libsecurity_keychain/lib/SecItem.cpp')
        for header in ('SecItemCopyMatching(CFDictionaryRef query, CFTypeRef *result)',
                       'SecItemAdd(CFDictionaryRef attributes, CFTypeRef *result)',
                       'SecItemUpdate(CFDictionaryRef query, CFDictionaryRef attributesToUpdate)',
                       'SecItemDelete(CFDictionaryRef query)'):
            self.assertRegex(definition(items, header),
                             r'#if defined\(DARLING\)\n\s+if \(DarlingKeychainHandles\(')
        store = self.patched('security', 'OSX/sec/Security/DarlingKeychain.m')
        handles = function(store, 'DarlingKeychainHandles')
        self.assertIn('CFDictionaryGetValue(query, kSecUseDataProtectionKeychain) != kCFBooleanTrue', handles)
        self.assertIn('"Library", "Keychains", "Darling"', store)
        self.assertIn('static const char storeName[] = "items-v1.plist";', store)
        key = self.patched('security', 'OSX/sec/Security/SecKey.m')
        self.assertRegex(key, r'CFEqual\(tokenID, kSecAttrTokenIDSecureEnclave\)\) \{\n\s+result = errSecNotAvailable;')


if __name__ == '__main__':
    unittest.main()

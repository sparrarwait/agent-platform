// se-sign: the platform's root of trust, a P-256 key inside the Secure Enclave (decision B6).
//
//   se-sign create --key <file>   make the key; <file> gets the enclave's encrypted handle
//   se-sign pubkey --key <file>   print the public key (PEM)
//   se-sign sign   --key <file>   sign stdin; print a DER ECDSA SHA-256 signature
//
// The key file is useless on any other Mac: only this Secure Enclave can use the handle.
//
// The Secure Enclave also ties a key to where it was made. A key made from a Terminal session
// can't sign for a launch daemon, nor the other way round, even as the same user or as root
// (AKSError -536362989, tested on macOS 27.3.1). The issuer is a launch daemon, so its key is
// made by one too: mac/ansible/roles/appliance does that, and builds this file.
import CryptoKit
import Foundation
import Security

func fail(_ message: String) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(1)
}

let args = CommandLine.arguments
guard args.count == 4, args[2] == "--key" else {
    fail("usage: se-sign create|pubkey|sign --key <file>")
}
let command = args[1]
let keyURL = URL(fileURLWithPath: args[3])

guard SecureEnclave.isAvailable else { fail("no Secure Enclave on this machine") }

func loadKey() -> SecureEnclave.P256.Signing.PrivateKey {
    guard let data = try? Data(contentsOf: keyURL),
          let key = try? SecureEnclave.P256.Signing.PrivateKey(dataRepresentation: data)
    else { fail("cannot load key handle from \(keyURL.path)") }
    return key
}

switch command {
case "create":
    if FileManager.default.fileExists(atPath: keyURL.path) { fail("refusing to overwrite \(keyURL.path)") }
    // Usable once the Mac has been unlocked after a start, also while the screen is locked.
    var problem: Unmanaged<CFError>?
    guard let access = SecAccessControlCreateWithFlags(
        nil, kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly, .privateKeyUsage, &problem
    ) else { fail("access control failed: \(String(describing: problem?.takeRetainedValue()))") }
    let key: SecureEnclave.P256.Signing.PrivateKey
    do {
        key = try SecureEnclave.P256.Signing.PrivateKey(accessControl: access)
        // Prove it signs before anything depends on it.
        let test = Data("se-sign self-test".utf8)
        guard key.publicKey.isValidSignature(try key.signature(for: test), for: test) else {
            fail("the new key's test signature is wrong")
        }
    } catch { fail("key creation failed: \(error)") }
    guard FileManager.default.createFile(
        atPath: keyURL.path, contents: key.dataRepresentation, attributes: [.posixPermissions: 0o600]
    ) else { fail("cannot write \(keyURL.path)") }
    print(key.publicKey.pemRepresentation)
case "pubkey":
    print(loadKey().publicKey.pemRepresentation)
case "sign":
    let message = FileHandle.standardInput.readDataToEndOfFile()
    do {
        FileHandle.standardOutput.write(try loadKey().signature(for: message).derRepresentation)
    } catch { fail("signing failed: \(error)") }
default:
    fail("unknown command \(command)")
}

// se-sign: the platform's root of trust, a P-256 key inside the Secure Enclave (decision B6).
//
//   se-sign create --key <file>   make the key; <file> gets the enclave's encrypted handle
//   se-sign pubkey --key <file>   print the public key (PEM)
//   se-sign sign   --key <file>   sign stdin; print a DER ECDSA SHA-256 signature
//
// The key file is useless on any other Mac: only this Secure Enclave can use the handle.
// Build on the Mac with:  swiftc -O mac/identity/se-sign.swift -o /opt/agent-platform/bin/se-sign
import CryptoKit
import Foundation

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
    guard let key = try? SecureEnclave.P256.Signing.PrivateKey() else { fail("key creation failed") }
    guard FileManager.default.createFile(
        atPath: keyURL.path, contents: key.dataRepresentation, attributes: [.posixPermissions: 0o600]
    ) else { fail("cannot write \(keyURL.path)") }
    print(key.publicKey.pemRepresentation)
case "pubkey":
    print(loadKey().publicKey.pemRepresentation)
case "sign":
    let message = FileHandle.standardInput.readDataToEndOfFile()
    guard let signature = try? loadKey().signature(for: message) else { fail("signing failed") }
    FileHandle.standardOutput.write(signature.derRepresentation)
default:
    fail("unknown command \(command)")
}

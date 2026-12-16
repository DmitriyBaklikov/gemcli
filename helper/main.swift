// GemcliHelper: the only part of gemcli that holds the Accessibility permission.
// It can look at and press things in one app only, Gemini. All logic lives in Python,
// so this binary rarely changes (a rebuild makes macOS ask for the permission again).
// Protocol: one JSON command per stdin line, one JSON reply per stdout line.
import AppKit
import ApplicationServices

let geminiBundleID = "com.google.GeminiMacOS"
let maxNodes = 5000
let maxDepth = 60

struct HelperError: Error { let message: String }

var elements: [AXUIElement] = []

func gemini() throws -> NSRunningApplication {
    guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: geminiBundleID).first else {
        throw HelperError(message: "gemini_not_running")
    }
    return app
}

func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
    var value: CFTypeRef?
    return AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success ? value : nil
}

func children(_ element: AXUIElement, _ name: String = kAXChildrenAttribute) -> [AXUIElement] {
    attribute(element, name) as? [AXUIElement] ?? []
}

func describe(_ element: AXUIElement, id: Int, parent: Int) -> [String: Any] {
    var node: [String: Any] = ["id": id, "parent": parent]
    let names = ["role": kAXRoleAttribute, "subrole": kAXSubroleAttribute, "title": kAXTitleAttribute,
                 "description": kAXDescriptionAttribute, "value": kAXValueAttribute,
                 "help": kAXHelpAttribute, "identifier": "AXIdentifier"]
    for (key, name) in names {
        if let text = attribute(element, name) as? String, !text.isEmpty { node[key] = text }
    }
    if let enabled = attribute(element, kAXEnabledAttribute) as? Bool { node["enabled"] = enabled }
    return node
}

/// Snapshot of every Gemini window. Ids stay valid until the next snapshot.
func tree() throws -> [[String: Any]] {
    let root = AXUIElementCreateApplication(try gemini().processIdentifier)
    AXUIElementSetMessagingTimeout(root, 5)
    elements = []
    var nodes: [[String: Any]] = []
    func visit(_ element: AXUIElement, parent: Int, depth: Int) {
        guard nodes.count < maxNodes, depth < maxDepth else { return }
        let id = elements.count
        elements.append(element)
        nodes.append(describe(element, id: id, parent: parent))
        for child in children(element) { visit(child, parent: id, depth: depth + 1) }
    }
    for window in children(root, kAXWindowsAttribute) { visit(window, parent: -1, depth: 0) }
    return nodes
}

func element(_ command: [String: Any]) throws -> AXUIElement {
    guard let id = command["id"] as? Int, elements.indices.contains(id) else {
        throw HelperError(message: "unknown_element")
    }
    return elements[id]
}

func check(_ status: AXError, _ what: String) throws {
    if status != .success { throw HelperError(message: "\(what)_failed_\(status.rawValue)") }
}

/// Walks the menu bar by English titles, for example ["File", "Open Mini Chat"].
func pressMenu(_ path: [String]) throws {
    let root = AXUIElementCreateApplication(try gemini().processIdentifier)
    guard let bar = attribute(root, kAXMenuBarAttribute) else { throw HelperError(message: "no_menu_bar") }
    var current = bar as! AXUIElement
    for title in path {
        // Submenus sit inside an AXMenu wrapper.
        let items = children(current).flatMap { child in
            attribute(child, kAXRoleAttribute) as? String == kAXMenuRole ? children(child) : [child]
        }
        guard let next = items.first(where: { attribute($0, kAXTitleAttribute) as? String == title }) else {
            throw HelperError(message: "no_menu_item: \(title)")
        }
        current = next
    }
    try check(AXUIElementPerformAction(current, kAXPressAction as CFString), "menu")
}

func launchGemini() throws {
    guard let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: geminiBundleID) else {
        throw HelperError(message: "gemini_not_installed")
    }
    let options = NSWorkspace.OpenConfiguration()
    options.activates = false
    var finished = false
    var failure: Error?
    NSWorkspace.shared.openApplication(at: url, configuration: options) { _, error in
        DispatchQueue.main.async { failure = error; finished = true }
    }
    let deadline = Date().addingTimeInterval(30)
    while !finished && Date() < deadline { RunLoop.main.run(until: Date().addingTimeInterval(0.05)) }
    if let failure { throw HelperError(message: "launch_failed: \(failure.localizedDescription)") }
    if !finished { throw HelperError(message: "launch_timeout") }
}

func handle(_ command: [String: Any]) throws -> [String: Any] {
    // Let AppKit refresh its view of running and frontmost apps.
    RunLoop.main.run(until: Date().addingTimeInterval(0.01))
    switch command["cmd"] as? String {
    case "trusted":
        let prompt = command["prompt"] as? Bool ?? false
        let key = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
        return ["trusted": AXIsProcessTrustedWithOptions([key: prompt] as CFDictionary)]
    case "state":
        let app = try? gemini()
        let front = NSWorkspace.shared.frontmostApplication
        return ["running": app != nil, "active": app?.isActive ?? false, "hidden": app?.isHidden ?? false,
                "front_pid": Int(front?.processIdentifier ?? -1)]
    case "launch":
        try launchGemini()
        return [:]
    case "tree":
        return ["nodes": try tree()]
    case "press":
        try check(AXUIElementPerformAction(try element(command), kAXPressAction as CFString), "press")
        return [:]
    case "insert":
        guard let text = command["text"] as? String else { throw HelperError(message: "no_text") }
        try check(AXUIElementSetAttributeValue(try element(command), kAXSelectedTextAttribute as CFString,
                                               text as CFString), "insert")
        return [:]
    case "set_value":
        guard let text = command["text"] as? String else { throw HelperError(message: "no_text") }
        try check(AXUIElementSetAttributeValue(try element(command), kAXValueAttribute as CFString,
                                               text as CFString), "set_value")
        return [:]
    case "menu":
        guard let path = command["path"] as? [String], !path.isEmpty else { throw HelperError(message: "no_path") }
        try pressMenu(path)
        return [:]
    case "activate":
        // Only gives focus back to the app the user was in.
        guard let pid = command["pid"] as? Int, let app = NSRunningApplication(processIdentifier: pid_t(pid)) else {
            throw HelperError(message: "no_such_app")
        }
        return ["activated": app.activate()]
    default:
        throw HelperError(message: "unknown_command")
    }
}

setbuf(stdout, nil)
_ = NSApplication.shared
while let line = readLine() {
    var reply: [String: Any]
    do {
        guard let command = try JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any] else {
            throw HelperError(message: "bad_json")
        }
        reply = try handle(command)
        reply["ok"] = true
    } catch let error as HelperError {
        reply = ["ok": false, "error": error.message]
    } catch {
        reply = ["ok": false, "error": "bad_json"]
    }
    let data = try! JSONSerialization.data(withJSONObject: reply)
    print(String(decoding: data, as: UTF8.self))
}

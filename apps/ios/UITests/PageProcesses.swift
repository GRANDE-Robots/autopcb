// PageProcesses.swift
// Responsibility: finds and ends the simulator's processes that render web pages.
//
// Copyright: GRANDE Robots and Aaron John Sabu

import Darwin

/// The processes in which WebKit renders pages. The simulator runs them as processes
/// of the Mac, so a test can end them.
final class PageProcesses {
    /// Ends every page process, as iOS does when memory runs out.
    ///
    /// Outputs: the paths of the ended processes.
    func end() -> [String] {
        all().compactMap { pid in
            let path = path(of: pid)
            guard path.contains("com.apple.WebKit.WebContent") else { return nil }
            return kill(pid, SIGKILL) == 0 ? path : nil
        }
    }

    /// The identifiers of all processes.
    private func all() -> [pid_t] {
        var query = [CTL_KERN, KERN_PROC, KERN_PROC_ALL, 0]
        let stride = MemoryLayout<kinfo_proc>.stride
        var size = 0
        guard sysctl(&query, 4, nil, &size, nil, 0) == 0 else { return [] }
        var list = [kinfo_proc](repeating: kinfo_proc(), count: size / stride)
        guard sysctl(&query, 4, &list, &size, nil, 0) == 0 else { return [] }
        return list.prefix(size / stride).map { $0.kp_proc.p_pid }
    }

    /// The executable's path, which follows the argument count in the process's
    /// arguments; empty for a process of another user.
    private func path(of pid: pid_t) -> String {
        var query = [CTL_KERN, KERN_PROCARGS2, pid]
        var size = 0
        guard sysctl(&query, 3, nil, &size, nil, 0) == 0, size > 4 else { return "" }
        var bytes = [UInt8](repeating: 0, count: size)
        guard sysctl(&query, 3, &bytes, &size, nil, 0) == 0 else { return "" }
        return String(decoding: bytes.dropFirst(4).prefix { $0 != 0 }, as: UTF8.self)
    }
}

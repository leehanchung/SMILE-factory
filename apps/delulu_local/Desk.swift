import SwiftUI
import AppKit

struct Entry: Codable, Identifiable, Hashable {
    let id: String, title: String, tag: String, detail: String
    var body, snippet: String?
    var icon: String {
        switch tag {
        case "note": "note.text"
        case "claude": "sun.max"
        case "codex": "chevron.left.forwardslash.chevron.right"
        case "agy": "sparkles"
        default: "tray"
        }
    }
}

struct Reply: Decodable {
    var items: [Entry]?
    var jobs: [ChatJob]?
    var eventsList: [TimelineEvent]?
    var checkpoints: [Checkpoint]?
    var projects: [String]?
    var text, source, id, native, error, last: String?
    var running: Bool?
    var traces, stored, deferred, errors, agy_stored, agy_deferred, extra_errors, messages, events: Int?
    var bronze_files, bronze_deferred: Int?
    var checked: Double?
}

let root = Bundle.main.bundleURL.resolvingSymlinksInPath().deletingLastPathComponent()

func process(_ args: [String]) -> Process {
    let p = Process()
    p.executableURL = root.appendingPathComponent(".venv/bin/python")
    p.currentDirectoryURL = root
    p.arguments = ["bridge.py"] + args
    return p
}

func request(_ inputs: [String:String], using supplied:Process?=nil) async -> Reply {
    await Task.detached {
        do {
            let p = supplied ?? process([]), input = Pipe(), output = Pipe()
            p.standardInput = input
            p.standardOutput = output
            try p.run()
            try input.fileHandleForWriting.write(contentsOf: JSONEncoder().encode(inputs))
            try input.fileHandleForWriting.close()
            let response = output.fileHandleForReading.readDataToEndOfFile()
            p.waitUntilExit()
            return try JSONDecoder().decode(Reply.self, from:response)
        } catch {
            return Reply(error:"Could not reach the local helper. Keep delulu.app in its worktree.")
        }
    }.value
}

final class Lifecycle: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender:NSApplication) -> Bool { false }
    func applicationShouldHandleReopen(_ sender:NSApplication, hasVisibleWindows flag:Bool) -> Bool {
        if !flag { sender.windows.first?.makeKeyAndOrderFront(nil) }
        return true
    }
}

struct ChatJob: Decodable, Identifiable {
    let id, title, provider: String
    var stage = "Running"
    var workers: [String:String] = [:]
    var result, error: String?
    var updated = Date.now.timeIntervalSince1970
    let team: Bool
}

// Keep process ownership at app scope, including while the window is closed.
@MainActor final class Activity: ObservableObject {
    static let limit = 3
    @Published private(set) var jobs: [ChatJob] = []
    @Published private(set) var stopping: Set<String> = []
    @Published private(set) var issue: String?
    private var processes: [String:Process] = [:]
    private var sessions: [String:String] = [:]
    // Failed prompts live only in this process, never in a saved job status.
    private var drafts: [String:String] = [:]
    private var generation = 0
    var running: Int {
        Set(jobs.filter { $0.stage == "Running" }.map(\.id)).union(processes.keys).count
    }
    func owns(_ id:String) -> Bool { processes[id] != nil }

    func busy(_ session:String) -> Bool { sessions.values.contains(session) }
    func hasDraft(_ id:String) -> Bool { drafts[id] != nil }
    func takeDraft(_ id:String) -> String? { drafts.removeValue(forKey:id) }

    func poll() async {
        let revision = generation
        let reply = await request(["action":"jobs"])
        guard !Task.isCancelled, revision == generation else { return }
        guard let history = reply.jobs else {
            issue = reply.error ?? "Could not load activity."
            return
        }
        issue = nil
        // Launch can precede the first durable record. Keep local startup failures too.
        let ids = Set(history.map(\.id))
        let local = jobs.filter { !ids.contains($0.id) && (owns($0.id) || hasDraft($0.id)) }
        jobs = (local + history).sorted { $0.updated > $1.updated }
    }

    func start(_ inputs:[String:String], resuming:String?, completion:@escaping (ChatJob)->Void) {
        guard running < Self.limit, let id = inputs["task"], let prompt = inputs["prompt"],
              let provider = inputs["provider"] else { return }
        let p = process([])
        let job = ChatJob(id:id, title:"Chat · " + String(id.prefix(6)), provider:provider, team:inputs["team"] == "1")
        processes[id] = p
        sessions[id] = resuming
        generation += 1
        jobs.insert(job, at:0)
        Task {
            let reply = await request(inputs, using:p)
            generation += 1
            processes[id] = nil
            sessions[id] = nil
            let stopped = stopping.remove(id) != nil
            var final = jobs.first { $0.id == id } ?? job
            final.updated = Date.now.timeIntervalSince1970
            final.result = reply.id ?? final.result
            if final.result == nil { drafts[id] = prompt }
            final.stage = final.result != nil ? "Complete" : (stopped ? "Stopped" : "Failed")
            final.error = final.stage == "Failed" ? reply.error ?? "No reply from the agent." : nil
            jobs.removeAll { $0.id == id }
            jobs.insert(final, at:0)
            completion(final)
        }
    }

    func stop(_ id:String) {
        guard let p = processes[id], stopping.insert(id).inserted else { return }
        Task {
            // A click can arrive before the detached request has launched its process.
            while processes[id] === p && !p.isRunning {
                try? await Task.sleep(for:.milliseconds(50))
            }
            if p.isRunning { p.terminate() }
        }
    }
}

struct ActivitySheet: View {
    @ObservedObject var activity: Activity
    @Binding var draft: String
    let open: (ChatJob)->Void
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(alignment:.leading,spacing:14) {
            HStack {
                Label("Activity",systemImage:"list.bullet.rectangle").font(.title2.bold())
                Spacer()
                Text("\(activity.running) of \(Activity.limit) running").monospacedDigit().foregroundStyle(.secondary)
                Button("Done") { dismiss() }.keyboardShortcut(.cancelAction)
            }
            if let issue=activity.issue { Text(issue).foregroundStyle(.orange) }
            Divider()
            ScrollView {
                LazyVStack(alignment:.leading,spacing:14) {
                    if activity.jobs.isEmpty { Text("Your chats will appear here.").foregroundStyle(.secondary) }
                    ForEach(activity.jobs) { job in
                        HStack(alignment:.top,spacing:12) {
                            if job.stage == "Running" { ProgressView().controlSize(.small) }
                            else if job.stage == "Complete" { Image(systemName:"checkmark.circle.fill").foregroundStyle(.tint) }
                            else { Image(systemName:"exclamationmark.circle").foregroundStyle(.orange) }
                            VStack(alignment:.leading,spacing:6) {
                                Text(verbatim:job.title).font(.headline).lineLimit(2).textSelection(.enabled)
                                HStack {
                                    Text(job.team ? "\(job.provider.capitalized) leads" : job.provider.capitalized)
                                    Text(activity.stopping.contains(job.id) ? "Stopping…" : job.stage)
                                    Text(Date(timeIntervalSince1970:job.updated),style:.relative)
                                }.font(.callout).foregroundStyle(.secondary)
                                ForEach(job.workers.keys.sorted(),id:\.self) { name in
                                    Text("\(name) · \(job.workers[name] ?? "")").font(.callout)
                                }
                                if let error=job.error { Text(verbatim:error).foregroundStyle(.red).textSelection(.enabled) }
                            }
                            Spacer()
                            if job.result != nil {
                                Button("Open result") { dismiss(); open(job) }
                            } else if activity.owns(job.id) {
                                Button("Stop",role:.destructive) { activity.stop(job.id) }
                                    .disabled(activity.stopping.contains(job.id))
                            } else if activity.hasDraft(job.id) {
                                Button("Restore draft") {
                                    guard draft.isEmpty, let text=activity.takeDraft(job.id) else { return }
                                    draft=text
                                    dismiss()
                                }.disabled(!draft.isEmpty)
                                    .help(draft.isEmpty ? "Restore the prompt only. Check the selected context before sending." :
                                          "Save or clear your current draft before restoring this one.")
                            }
                        }
                        Divider()
                    }
                }
            }
        }.padding(24).frame(width:570,height:460)
    }
}

struct Library: View {
    @State private var section = "Sessions"
    @State private var query = ""
    @State private var draft = ""
    @State private var provider = "claude"
    @State private var entries: [Entry] = []
    @State private var selected: String?
    @State private var info = Reply()
    @State private var previewData = Reply()
    @State private var previewID: String?
    @State private var previewRequest = UUID()
    @State private var plain = false
    @State private var timelineRefresh = 0
    @State private var error = ""
    @State private var showCheckpoints = false
    @State private var checkpoint: (id:String, label:String)?
    @ObservedObject var activity: Activity
    @State private var showActivity = false
    @State private var team = false
    @State private var follow: String?
    @State private var pinned: Entry?
    @State private var loadID = UUID()
    @State private var searching = false
    @State private var scanning = false
    @State private var archive = false
    @State private var phone = false
    @StateObject private var remote = Remote()
    @State private var importer = "claude"
    @State private var cloud = false
    @State private var channel = "Paste"
    @State private var returned = ""
    @State private var cloudTitle = ""
    @State private var projects: [String] = []
    @State private var project = ""
    @State private var filter = ""
    @State private var alias = ""
    @State private var link = ""
    @State private var portable = ""
    @State private var loadingHandoff = false
    @State private var handoffError = ""
    @State private var pulling = false
    @State private var cloudStatus = ""
    @FocusState private var composing: Bool
    @Environment(\.colorScheme) private var scheme
    var accent:Color { scheme == .dark ? Color(red:0.36,green:0.81,blue:0.73) : Color(red:0.02,green:0.41,blue:0.36) }
    var visibleEntries: [Entry] {
        if let pinned, pinned.id == selected, section == "Sessions", query.isEmpty,
           !entries.contains(where:{ $0.id == pinned.id }) { return [pinned] + entries }
        return entries
    }
    var current: Entry? { visibleEntries.first { $0.id == selected } }
    var canImport: Bool {
        switch channel {
        case "SSH": return !alias.isEmpty && !link.isEmpty
        case "Discord": return !project.isEmpty
        default: return !returned.trimmingCharacters(in:.whitespacesAndNewlines).isEmpty
        }
    }
    var preview: Reply { selected != nil && selected == previewID ? previewData : Reply() }
    var contextReady: Bool {
        guard let selected else { return true }
        guard current != nil else { return false }
        return section == "Briefings" || (selected == previewID && previewData.error == nil)
    }
    var existing: Bool { current != nil && preview.native == provider }
    var ready: Bool { info.running == true }
    var deferredCount: Int {
        (info.deferred ?? 0) + (info.agy_deferred ?? 0) + (info.bronze_deferred ?? 0)
    }
    var key: String { section + "|" + query }

    func load(_ keyAtStart:String) async {
        let token = UUID()
        loadID = token
        searching = true
        let result = await request(["action":"list","section":section,"query":query])
        guard key == keyAtStart, loadID == token else { return }
        entries = result.items ?? []
        if let e = result.error { error = e }
        searching = false
    }

    func readPreview(_ id: String, selecting: Bool) async {
        guard selected == id, !Task.isCancelled else { return }
        let source = section
        let token = UUID()
        let initialProvider = provider
        previewRequest = token
        let result = await request(["action":"preview","id":id,"section":source])
        guard !Task.isCancelled, token == previewRequest, selected == id, section == source else { return }
        previewData = result
        previewID = id
        error = result.error ?? ""
        if selecting && draft.isEmpty && provider == initialProvider, let native = result.native {
            provider = native
        }
        if !selecting && source == "Sessions" { timelineRefresh += 1 }
    }

    func refresh() async {
        guard !scanning else { return }
        scanning = true
        let outcome = await request(["action":"scan"])
        if let e = outcome.error { error = e }
        info = await request(["action":"status"])
        if section != "Notes" {
            await load(key)
            if let id=selected, section=="Sessions", previewID == id {
                await readPreview(id, selecting:false)
            }
        }
        scanning = false
    }

    func loadHandoff() async {
        guard let id = selected, section == "Sessions", cloud else { return }
        loadingHandoff = true
        let reply = await request(["action":"portable","id":id])
        guard !Task.isCancelled, cloud, selected == id else { return }
        portable = reply.text ?? ""
        handoffError = reply.error ?? ""
        loadingHandoff = false
    }

    func bringBack() async {
        guard !pulling, canImport else { return }
        pulling=true
        let inputs:[String:String]
        switch channel {
        case "SSH": inputs=["action":"pull","alias":alias,"link":link,"provider":importer]
        case "Discord": inputs=["action":"modal","project":project]
        default: inputs=["action":"paste","title":cloudTitle,"body":returned]
        }
        let r=await request(inputs)
        cloudStatus=r.error ?? r.text ?? "Saved \(r.events ?? 0) events."
        if r.error == nil {
            if inputs["action"] == "paste", inputs["body"] == returned, inputs["title"] == cloudTitle {
                returned=""
                cloudTitle=""
            }
            await refresh()
        }
        pulling=false
    }

    func openResult(_ id:String, title:String="Saved session", provider:String="session") {
        follow = nil
        checkpoint = nil
        // Activity can point to sessions older than the recent list's display limit.
        pinned = Entry(id:id,title:title,tag:provider,detail:"Saved session")
        let reload = section == "Sessions" && query.isEmpty
        if !reload { entries = [] }
        section = "Sessions"
        query = ""
        let same = selected == id
        selected = id
        if reload { Task { await load(key) } }
        if same {
            Task { await readPreview(id, selecting:false) }
        }
    }

    var busySession: Bool {
        guard existing, let selected else { return false }
        return activity.busy(selected)
    }

    var canSend: Bool {
        activity.running < Activity.limit && ready && contextReady && !searching && !busySession &&
            !draft.trimmingCharacters(in:.whitespacesAndNewlines).isEmpty
    }

    var sendLabel: String {
        if !contextReady { return preview.error == nil && current != nil ? "Loading…" : "Check selection" }
        if team { return "Start team" }
        if checkpoint != nil { return "Branch" }
        if existing { return "Continue" }
        return current == nil ? "Start chat" : "Hand off"
    }

    func send() {
        guard canSend else { return }
        error = ""
        let task = UUID().uuidString.lowercased()
        var inputs = ["action":"ask","prompt":draft,"provider":provider,"section":section,
                      "task":task,"team":team ? "1" : "0"]
        if let point = checkpoint {
            inputs["checkpoint"] = point.id
            checkpoint = nil
        } else if let entry = current {
            inputs["id"]=entry.id
            inputs["title"]=entry.title
            inputs["body"]=entry.body ?? ""
        }
        draft = ""
        team = false
        follow = task
        composing = true
        activity.start(inputs,resuming:existing ? selected : nil) { job in
            guard follow == task, draft.isEmpty, !team, !showActivity, !showCheckpoints, !cloud, !phone, !archive else { return }
            follow = nil
            if let id=job.result {
                openResult(id,title:job.title,provider:job.provider)
            } else {
                error = job.error ?? ""
                if !error.isEmpty { error += " Restore your draft in Activity." }
            }
        }
    }

    var activityButton: some View {
        Button { showActivity = true } label: {
            HStack {
                if activity.running > 0 { ProgressView().controlSize(.small) }
                else { Image(systemName:"list.bullet.rectangle") }
                Text("Activity").fontWeight(.medium)
                Spacer()
                if activity.running > 0 { Text("\(activity.running) of \(Activity.limit) running").monospacedDigit() }
                else if let last=activity.jobs.first { Text(last.stage).foregroundStyle(.secondary) }
                Image(systemName:"chevron.right").font(.caption)
            }.padding(10).background(.quaternary.opacity(0.4),in:RoundedRectangle(cornerRadius:9))
        }.buttonStyle(.plain).help("View tasks, stop a chat or open a result")
    }

    var toolbarButtons: some View {
        HStack {
            Button { showCheckpoints=true } label: {
                Label("Checkpoints",systemImage:"bookmark")
            }
            Button {
                portable = ""
                cloudStatus = ""
                handoffError = ""
                loadingHandoff = selected != nil && section == "Sessions"
                cloud=true
            } label: { Label("Cloud",systemImage:"icloud") }
            Button { phone=true } label: { Label(remote.active ? "Phone on" : "Phone",systemImage:"iphone") }
            Button("Archive") { archive=true }
        }
    }

    var sidebar: some View {
        VStack(alignment:.leading,spacing:15) {
            HStack {
                Image(systemName:"bubble.left.and.text.bubble.right.fill").foregroundStyle(accent)
                Text("delulu").font(.system(size:25,weight:.bold,design:.rounded))
                Spacer()
                Button { follow=nil; checkpoint=nil; selected=nil; composing=true } label: {
                    Image(systemName:"square.and.pencil").font(.title3)
                }.buttonStyle(.plain).help("New conversation").keyboardShortcut("n")
            }
            CodexProjectButton()
            activityButton
            Picker("Source",selection:Binding(get:{ section },set:{
                section=$0; query=""; selected=nil; entries=[]; follow=nil
            })) {
                ForEach(["Sessions","Notes","Briefings"],id:\.self) { Text($0) }
            }.labelsHidden().pickerStyle(.segmented)
            HStack {
                Image(systemName:"magnifyingglass").foregroundStyle(.secondary)
                TextField("Search \(section.lowercased())",text:Binding(get:{ query },set:{ query=$0; selected=nil; follow=nil })).textFieldStyle(.plain)
                if searching { ProgressView().controlSize(.small) }
                if !query.isEmpty {
                    Button { query=""; selected=nil; follow=nil } label: { Image(systemName:"xmark.circle.fill") }.buttonStyle(.plain)
                }
            }.padding(9).background(.background,in:RoundedRectangle(cornerRadius:9))
            if section=="Briefings" {
                Text("Last sweep  \(info.last?.prefix(16).replacingOccurrences(of:"T",with:" ") ?? "Unknown")").foregroundStyle(.secondary)
            }
            List(visibleEntries,selection:$selected) { item in
                HStack(alignment:.top,spacing:10) {
                    Image(systemName:item.icon).frame(width:20,height:20)
                    VStack(alignment:.leading,spacing:5) {
                        Text(item.title).lineLimit(2).fontWeight(.medium)
                        Text(item.detail).lineLimit(1).font(.caption).foregroundStyle(.secondary)
                    }
                }.padding(.vertical,6).tag(item.id)
            }.listStyle(.sidebar).scrollContentBackground(.hidden)
            .overlay { if !searching && visibleEntries.isEmpty { Text("No matches").foregroundStyle(.secondary) } }
            HStack {
                Image(systemName:"internaldrive")
                Text("\(info.traces ?? 0) sessions on this Mac")
                Spacer()
                Button { Task { await refresh() } } label: { Image(systemName:"arrow.clockwise") }
                    .disabled(scanning).buttonStyle(.plain).keyboardShortcut("r")
            }.font(.callout).foregroundStyle(.secondary)
        }.padding(16).frame(width:336).background(.regularMaterial)
    }

    var body: some View {
        HStack(spacing:0) {
            sidebar
            Divider()
            VStack(alignment:.leading,spacing:14) {
                HStack {
                    Circle().fill(ready ? accent : Color.orange).frame(width:8,height:8)
                        .help(ready ? "On this Mac" : "Building index…")
                    ViewThatFits(in:.horizontal) {
                        HStack {
                            Text(ready ? "On this Mac" : "Building index…").foregroundStyle(.secondary)
                            Spacer()
                            toolbarButtons
                        }
                        HStack { Spacer(); toolbarButtons.labelStyle(.titleOnly) }
                    }
                }
                if let item=current {
                    Text(item.title).font(.title2.weight(.semibold)).lineLimit(3).textSelection(.enabled)
                    HStack {
                        Text(item.tag).fontWeight(.medium)
                        Text(item.detail).foregroundStyle(.secondary).lineLimit(1)
                        Spacer()
                        if section=="Sessions" {
                            Picker("Session view", selection:$plain) {
                                Text("Timeline").tag(false)
                                Text("Transcript").tag(true)
                            }.labelsHidden().pickerStyle(.segmented).fixedSize()
                        }
                        if let path=preview.source {
                            Button("Reveal") { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath:path)]) }
                        }
                    }
                    Divider()
                    if section=="Sessions" {
                        SessionTimeline(
                            session:item.id, agent:item.tag, transcript:preview.text ?? preview.error,
                            refresh:timelineRefresh, plain:plain, accent:accent
                        ).id(item.id)
                    } else {
                        ScrollView {
                            VStack(alignment:.leading,spacing:12) {
                                if section=="Notes", let snippet=item.snippet, !snippet.isEmpty, !query.isEmpty {
                                    VStack(alignment:.leading,spacing:6) {
                                        Label("Search excerpt",systemImage:"magnifyingglass")
                                            .font(.callout.weight(.semibold)).foregroundStyle(accent)
                                        Text(verbatim:snippet).lineSpacing(3).textSelection(.enabled)
                                    }.frame(maxWidth:.infinity,alignment:.leading)
                                        .padding(12).background(accent.opacity(0.09),in:RoundedRectangle(cornerRadius:10))
                                }
                                Text(verbatim:preview.text ?? item.body ?? "Reading…").lineSpacing(4)
                                    .frame(maxWidth:.infinity,alignment:.leading).textSelection(.enabled)
                            }
                        }.id(item.id)
                    }
                } else {
                    ScrollView {
                        VStack(alignment:.leading,spacing:14) {
                            Image(systemName:"bubble.left.and.text.bubble.right.fill").font(.system(size:42)).foregroundStyle(accent)
                            Text("Where were we?").font(.system(size:34,weight:.bold,design:.rounded))
                            Text("Pick a session, a note or a briefing. Or start here.").font(.title3).foregroundStyle(.secondary)
                            ForEach(["What changed since my last briefing?","Find my last conversation about delulu.","What did I save about always-on agents?"],id:\.self) { prompt in
                                Button { draft=prompt; composing=true } label: {
                                    Label(prompt,systemImage:"arrow.down.right").foregroundStyle(accent)
                                }.buttonStyle(.plain)
                            }
                        }.frame(maxWidth:.infinity,alignment:.leading)
                    }.defaultScrollAnchor(.center)
                }
                if !error.isEmpty { Text(error).foregroundStyle(.red).textSelection(.enabled) }
                if (info.extra_errors ?? 0)>0 || (info.errors ?? 0)>0 || deferredCount > 0 { Text("Some sources were deferred or unavailable. Refresh to retry.").foregroundStyle(.orange) }
                VStack(alignment:.leading,spacing:12) {
                    if let point = checkpoint {
                        HStack {
                            Label("Branch from \(point.label)",systemImage:"bookmark.fill")
                                .foregroundStyle(accent).lineLimit(1).help(point.label)
                            Spacer()
                            Button("Clear") { checkpoint=nil }
                        }
                    }
                    if busySession {
                        HStack {
                            Text("This session is running.").foregroundStyle(.secondary)
                            Button("New conversation") { follow=nil; selected=nil; composing=true }
                        }
                    }
                    TextField("Ask delulu…",text:$draft,axis:.vertical).lineLimit(2...7).textFieldStyle(.plain)
                        .font(.body).focused($composing)
                    HStack {
                        Picker("Agent",selection:$provider) {
                            Text("Claude").tag("claude")
                            Text("Codex").tag("codex")
                        }.labelsHidden().fixedSize()
                        Toggle("Team",isOn:$team).toggleStyle(.checkbox)
                            .help("Use Claude and Codex for this turn only")
                        Spacer()
                        Button { send() } label: {
                            Label(sendLabel,systemImage:"arrow.up")
                        }.buttonStyle(.borderedProminent).keyboardShortcut(.return,modifiers:.command)
                            .disabled(!canSend)
                    }
                }.padding(14).background(.quaternary.opacity(0.35),in:RoundedRectangle(cornerRadius:14))
                if team {
                    Label("Both Claude and Codex receive your prompt and context this turn. \(provider.capitalized) splits the work and reviews the results.",systemImage:"exclamationmark.triangle.fill")
                        .foregroundStyle(.orange).font(.callout).fixedSize(horizontal:false,vertical:true)
                } else {
                    Text(checkpoint != nil ? "Starts a new session with your message and a copy of the saved checkpoint." : existing ? "Sends your message to this thread’s current provider." :
                     "The provider receives your message, a selected excerpt and any context it retrieves.")
                    .foregroundStyle(.secondary).font(.caption)
                }
            }.padding(24).frame(minWidth:500,maxWidth:.infinity,maxHeight:.infinity,alignment:.topLeading)
        }
        .tint(accent).frame(minWidth:860,minHeight:600)
        .onChange(of:selected) {
            follow=nil
            if selected != nil { checkpoint=nil }
        }
        .onChange(of:draft) { if !draft.isEmpty { follow=nil } }
        .onChange(of:provider) { follow=nil }
        .onChange(of:team) { if team { follow=nil } }
        .task(id:showActivity || activity.running > 0) {
            while !Task.isCancelled {
                await activity.poll()
                try? await Task.sleep(for:.seconds(showActivity || activity.running > 0 ? 2 : 15))
            }
        }
        .sheet(isPresented:$showCheckpoints) {
            CheckpointSheet(source:section == "Sessions" ? selected : nil, onBranch:{ id, label in
                follow=nil
                selected=nil
                checkpoint=(id,label)
                showCheckpoints=false
                composing=true
            }, onOpen:{ id in
                showCheckpoints=false
                openResult(id)
            })
        }
        .sheet(isPresented:$showActivity) {
            ActivitySheet(activity:activity,draft:$draft) { job in
                if let id=job.result { openResult(id,title:job.title,provider:job.provider) }
            }
        }
        .task(id:key) {
            if !query.isEmpty { try? await Task.sleep(for:.milliseconds(320)) }
            if !Task.isCancelled { await load(key) }
        }
        .task(id:selected) {
            previewID=nil
            guard let id=selected, section != "Briefings" else {return}
            await readPreview(id, selecting:true)
        }
        .task {
            var cycle=0
            while !Task.isCancelled {
                let status=await request(["action":"status"])
                info=status
                if cycle == 0 || (remote.active && cycle % 4 == 0) || cycle % 60 == 0 { await refresh() }
                else if cycle % 12 == 0 && section != "Notes" { await load(key) }
                cycle+=1
                try? await Task.sleep(for:.seconds(5))
            }
        }
        .onChange(of:remote.active) { if !remote.active { Task { await refresh() } } }
        .sheet(isPresented:$cloud) {
            VStack(alignment:.leading,spacing:14) {
                Label("Move between machines",systemImage:"icloud").font(.title2.bold())
                Text("Review this excerpt before pasting it into another agent. Remove private details before sharing.").fixedSize(horizontal:false,vertical:true)
                if current != nil && section=="Sessions" {
                    TextEditor(text:$portable).font(.body).frame(height:140)
                        .disabled(loadingHandoff)
                        .overlay { if loadingHandoff { ProgressView().controlSize(.small) } }
                        .task(id:selected) { await loadHandoff() }
                    if !handoffError.isEmpty { Text(handoffError).foregroundStyle(.red) }
                    Button("Copy edited handoff") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(portable,forType:.string)
                        cloudStatus="Copied to the system clipboard."
                    }.disabled(loadingHandoff || portable.isEmpty)
                } else {
                    Text("Select a session to prepare a handoff.").foregroundStyle(.secondary)
                }
                Divider()
                Text("Bring a thread back").font(.headline)
                Picker("Source",selection:$channel) {
                    ForEach(["Paste","SSH","Discord"],id:\.self) { Text($0) }
                }.pickerStyle(.segmented).labelsHidden().disabled(pulling)
                if channel=="Paste" {
                    TextField("Title",text:$cloudTitle)
                    Text("Paste the remote transcript or result below. Only what you paste will be saved.").foregroundStyle(.secondary)
                    TextEditor(text:$returned).frame(height:95)
                } else if channel=="SSH" {
                    Text("Import one transcript from your trusted host with Python 3. Repeat to refresh.")
                    TextField("SSH alias",text:$alias)
                    Picker("Agent",selection:$importer) {
                        Text("Claude").tag("claude")
                        Text("Codex").tag("codex")
                        Text("agy").tag("agy")
                    }.pickerStyle(.segmented)
                    TextField("Session UUID",text:$link)
                } else {
                    Text("Import the selected Discord workspace’s Claude transcripts from Modal, including subagents. Only select your own project.").fixedSize(horizontal:false,vertical:true)
                    Button("List Modal projects") {
                        pulling=true
                        Task {
                            let r=await request(["action":"projects"])
                            projects=r.projects ?? []
                            project=""
                            cloudStatus=r.error ?? "Found \(projects.count) projects."
                            pulling=false
                        }
                    }.disabled(pulling)
                    if !projects.isEmpty {
                        TextField("Filter projects",text:$filter).onChange(of:filter){project=""}
                        Picker("Project",selection:$project) {
                            Text("Select…").tag("")
                            ForEach(projects.filter {filter.isEmpty || $0.localizedCaseInsensitiveContains(filter)},id:\.self) { Text($0) }
                        }
                    }
                }
                if !cloudStatus.isEmpty { Text(cloudStatus).foregroundStyle(.secondary).textSelection(.enabled) }
                HStack {
                    Button("Done") { cloud=false }.keyboardShortcut(.cancelAction)
                    Spacer()
                    if pulling { ProgressView().controlSize(.small) }
                    Button("Import to Mac") { Task { await bringBack() } }.disabled(!canImport || pulling)
                }
            }.padding(26).frame(width:490)
        }
        .sheet(isPresented:$archive) {
            VStack(alignment:.leading,spacing:16) {
                Label("Local archive",systemImage:"externaldrive").font(.title2.bold())
                if let checked=info.checked {
                    Text("Last scan  \(Date(timeIntervalSince1970:checked).formatted())").foregroundStyle(.secondary)
                }
                Grid(alignment:.leading,horizontalSpacing:28,verticalSpacing:10) {
                    GridRow {Text("Searchable sessions");Text("\(info.traces ?? 0)")}
                    GridRow {Text("Transcript files");Text("\(info.stored ?? 0)")}
                    GridRow {Text("agy and legacy files");Text("\(info.agy_stored ?? 0)")}
                    GridRow { Text("Nightly archive references"); Text("\(info.bronze_files ?? 0)") }
                    GridRow { Text("Deferred"); Text("\(deferredCount)") }
                    GridRow {Text("Errors");Text("\((info.errors ?? 0)+(info.extra_errors ?? 0))")}
                }.monospacedDigit()
                Text("Raw archives can include private text, credentials and tool results. They stay on this Mac without an automatic expiry.").fixedSize(horizontal:false,vertical:true)
                HStack {
                    Button("Show files") {
                        NSWorkspace.shared.open(FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("projects/traces/collected"))
                    }
                    Button("Scan now") { Task { await refresh() } }.disabled(scanning)
                    if scanning { ProgressView().controlSize(.small) }
                    Spacer()
                    Button("Done") { archive=false }.keyboardShortcut(.cancelAction)
                }
            }.padding(26).frame(width:470)
        }
        .sheet(isPresented:$phone) {
            PhonePanel(remote:remote, session:preview.native=="claude" ? selected : nil,
                       busy:activity.running > 0)
        }
    }
}

private struct CodexProjectButton: View {
    @State private var opening = false
    @State private var failure = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button {
                Task { await openProject() }
            } label: {
                Label(opening ? "Opening delulu…" : "Open delulu in Codex",
                      systemImage: "arrow.up.forward.app")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.large)
            .disabled(opening)
            .help("Open SMILE-factory/data/delulu in Codex")
            if !failure.isEmpty {
                Text(verbatim: failure).font(.callout).foregroundStyle(.red)
                    .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
            }
        }
    }

    private func openProject() async {
        guard !opening else { return }
        opening = true
        failure = ""
        defer { opening = false }
        guard let app = NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.openai.codex") else {
            failure = "Install the ChatGPT desktop app to open delulu in Codex."
            return
        }
        let reply = await request(["action":"codexProject"])
        guard let path = reply.text, path.hasPrefix("/") else {
            failure = reply.error ?? "Could not prepare the SMILE-factory/data/delulu project."
            return
        }
        let project = URL(fileURLWithPath: path, isDirectory: true)
        do {
            _ = try await NSWorkspace.shared.open([project], withApplicationAt: app, configuration: .init())
        } catch {
            failure = "Choose SMILE-factory/data/delulu in Codex."
        }
    }
}

private struct PhonePanel: View {
    @ObservedObject var remote: Remote
    let session: String?
    let busy: Bool
    @Environment(\.dismiss) private var dismiss
    @State private var alternatives = false

    private var controls: some View {
        VStack(alignment:.leading, spacing:12) {
            Text("Codex on this Mac").font(.headline)
            Text("Keep this Mac awake and online. Use the same ChatGPT account and workspace on both devices.")
            CodexProjectButton()
            Text("On this Mac, open ChatGPT → Settings → Connections → Control this Mac or PC. Scan the pairing code with your iPhone.")
            Text("On iPhone, open ChatGPT → Codex or Remote → this Mac → delulu and choose your chat.")
            Label("The eight delulu tools are read-only. Remote access uses this Mac’s existing permissions and can reach other projects.",
                  systemImage:"exclamationmark.triangle").foregroundStyle(.secondary)
            Divider()
            DisclosureGroup("Alternative remote controls", isExpanded:$alternatives) {
                VStack(alignment:.leading, spacing:10) {
                    Text("The desktop connection above works without a second remote process. Keep delulu running if you use a CLI connection below.")
                    Button("Start Codex CLI Remote Control") { remote.start("codex","") }.disabled(busy)
                    Divider()
                    Text("Anthropic relays and stores the synced Claude transcript and tool events.")
                    Text(session == nil ? "Claude will start a new restricted chat." : "Claude will resume the selected chat.")
                        .foregroundStyle(.secondary)
                    Button(session == nil ? "Start Claude Remote Control" : "Connect this Claude session") {
                        remote.start("claude",session ?? "")
                    }.disabled(busy)
                    if busy { Text("Wait for your active chats to finish first.").foregroundStyle(.secondary) }
                }.frame(maxWidth:.infinity,alignment:.leading).padding(.top,8)
            }
        }.frame(maxWidth:.infinity,alignment:.leading)
    }

    var body: some View {
        VStack(alignment:.leading,spacing:14) {
            Label("Continue on your phone",systemImage:"iphone").font(.title2.bold())
            ScrollView {
                VStack(alignment:.leading,spacing:14) {
                    if !remote.active { controls }
                    if !remote.screen.isEmpty {
                        Text(verbatim:remote.screen).font(.system(size:11,design:.monospaced))
                            .frame(maxWidth:.infinity,alignment:.leading)
                            .padding(10).background(.quaternary,in:RoundedRectangle(cornerRadius:9))
                    }
                }.padding(.trailing,8)
            }
            HStack {
                if remote.active {
                    ForEach(["up","down","escape","enter"],id:\.self) { key in
                        Button(key.capitalized) { remote.key(key) }
                    }
                    Button("Stop remote",role:.destructive) { remote.stop() }
                }
                Spacer()
                Button("Done") { dismiss() }.keyboardShortcut(.cancelAction)
            }
        }.padding(26).frame(width:660,height:remote.active || alternatives ? 535 : 410)
    }
}

@MainActor final class Remote: ObservableObject {
    @Published var active=false
    @Published var screen=""
    var child: Process?
    var input: Pipe?

    func start(_ provider:String,_ id:String) {
        guard !active else { return }
        let p=process(["phone",provider,id]), stdin=Pipe(), out=Pipe()
        p.standardInput=stdin
        p.standardOutput=out
        input=stdin
        child=p
        screen="Starting the provider…"
        do { try p.run() }
        catch { screen="Could not start Remote Control."; return }
        active=true
        Task.detached {
            do {
                for try await line in out.fileHandleForReading.bytes.lines {
                    if let text=try? JSONDecoder().decode(String.self,from:Data(line.utf8)) {
                        await MainActor.run { self.screen=text }
                    }
                }
            } catch {}
            p.waitUntilExit()
            await MainActor.run {
                self.active=false
                self.screen += "\nRemote process ended."
                self.child=nil
                self.input=nil
            }
        }
    }

    func key(_ key:String) {
        try? input?.fileHandleForWriting.write(contentsOf:Data((key+"\n").utf8))
    }

    func stop() {
        if let child, child.isRunning { child.terminate() }
        try? input?.fileHandleForWriting.close()
    }
}

@main struct Desk: App {
    @StateObject private var activity = Activity()
    @NSApplicationDelegateAdaptor(Lifecycle.self) private var lifecycle
    var body: some Scene {
        Window("delulu",id:"desk") { Library(activity:activity) }.defaultSize(width:1020,height:730)
    }
}

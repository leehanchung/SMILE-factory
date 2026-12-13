import SwiftUI

struct TimelineEvent: Decodable, Equatable, Sendable {
    let kind, text, when, detail: String

    var timestamp: String {
        guard !when.isEmpty else { return "" }
        let date = (try? Date(when, strategy: .iso8601))
            ?? (try? Date(when, strategy: .iso8601.time(includingFractionalSeconds: true)))
        return date?.formatted(date: .abbreviated, time: .shortened) ?? when
    }
}

struct SessionTimeline: View {
    let session: String
    let agent: String
    let transcript: String?
    let refresh: Int
    let plain: Bool
    let accent: Color
    @State private var events: [TimelineEvent]?
    @State private var issue: String?
    @State private var query = ""
    @State private var revision = UUID()

    var body: some View {
        Group {
            if plain || events?.isEmpty == true {
                ScrollView {
                    VStack(alignment: .leading, spacing: 12) {
                        if !plain {
                            Label(issue ?? "No timeline events. Showing the transcript.", systemImage: "text.alignleft")
                                .font(.callout).foregroundStyle(.secondary)
                        }
                        Text(verbatim: transcript ?? "Reading…").lineSpacing(4).textSelection(.enabled)
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }.defaultScrollAnchor(.bottom)
            } else if let events {
                TimelineList(events: events, agent: agent, accent: accent, query: $query)
                    .id(revision)
            } else {
                ProgressView("Reading conversation…")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .task(id: refresh) {
            // Avoid launching a scanner for every row when moving rapidly through the sidebar.
            try? await Task.sleep(for: .milliseconds(100))
            guard !Task.isCancelled else { return }
            let reply = await request(["action":"timeline", "id":session])
            guard !Task.isCancelled else { return }
            issue = reply.error
            let next = (reply.eventsList ?? []).filter {
                ["user", "assistant", "tools", "subagent", "event"].contains($0.kind)
            }
            if events != next {
                // Match ranges belong to this exact snapshot of the session.
                revision = UUID()
                events = next
            }
        }
    }
}

private struct TimelineHit: Sendable {
    static let limit = 1000
    let row: Int
    let detail: Bool
    let range: Range<String.Index>

    static func find(_ query: String, in events: [TimelineEvent]) -> [TimelineHit] {
        guard !query.isEmpty else { return [] }
        var hits: [TimelineHit] = []
        for (row, event) in events.enumerated() {
            // Search the displayed message and allowlisted tool summary only.
            for detail in [false, true] {
                if detail && event.kind != "tools" { continue }
                let text = detail ? event.detail : event.text
                var start = text.startIndex
                while start < text.endIndex {
                    if Task.isCancelled { return [] }
                    guard let range = text.range(of: query, options: .caseInsensitive,
                                                 range: start..<text.endIndex),
                          range.upperBound > start else { break }
                    hits.append(TimelineHit(row: row, detail: detail, range: range))
                    if hits.count > limit { return hits }
                    start = range.upperBound
                }
            }
        }
        return hits
    }

    func highlight(_ text: String) -> Text {
        var match = AttributedString(text[range])
        match.backgroundColor = .yellow
        match.foregroundColor = .black
        return Text(AttributedString(text[..<range.lowerBound]) + match + AttributedString(text[range.upperBound...]))
    }
}

private struct TimelineList: View {
    let events: [TimelineEvent]
    let agent: String
    let accent: Color
    @Binding var query: String
    @FocusState private var finding: Bool
    @State private var hits: [TimelineHit] = []
    @State private var position = 0
    @State private var searching = false

    private var current: TimelineHit? { hits.indices.contains(position) ? hits[position] : nil }
    private var count: Int { min(hits.count, TimelineHit.limit) }

    private func jump(_ offset: Int, _ proxy: ScrollViewProxy) {
        guard count > 0 else { return }
        position = (position + offset + count) % count
        let hit = hits[position]
        let event = events[hit.row]
        let text = hit.detail ? event.detail : event.text
        // Aim inside a long turn instead of always jumping to its first line.
        let bytesBeforeHit = text.utf8.distance(from: text.startIndex, to: hit.range.lowerBound)
        let ratio = Double(bytesBeforeHit) / Double(max(1, text.utf8.count))
        let anchor = text.utf8.count > 1000 ? UnitPoint(x: 0.5, y: ratio) : .center
        proxy.scrollTo(hit.row, anchor: anchor)
    }

    private func bar(_ proxy: ScrollViewProxy) -> some View {
        HStack(spacing: 8) {
            Button { finding = true } label: {
                Image(systemName: "magnifyingglass")
            }.buttonStyle(.plain).keyboardShortcut("f").help("Find in the loaded timeline")
            TextField("Find in timeline", text: $query).focused($finding)
                .textFieldStyle(.plain).onSubmit { jump(1, proxy) }
            if query.isEmpty {
                Text("\(events.count) events").foregroundStyle(.secondary)
            } else {
                if searching {
                    ProgressView().controlSize(.small)
                } else {
                    Text(count == 0 ? "No matches" : "\(position + 1) of \(count)\(hits.count > count ? "+" : "")")
                        .monospacedDigit().foregroundStyle(.secondary)
                }
                Button { query = "" } label: {
                    Image(systemName: "xmark.circle.fill")
                }.buttonStyle(.plain).help("Clear search")
                HStack(spacing: 4) {
                    Button { jump(-1, proxy) } label: { Image(systemName: "chevron.up") }
                        .keyboardShortcut("g", modifiers: [.command, .shift]).help("Previous match")
                    Button { jump(1, proxy) } label: { Image(systemName: "chevron.down") }
                        .keyboardShortcut("g").help("Next match")
                }.disabled(count == 0)
            }
            Button {
                query = ""
                finding = false
                proxy.scrollTo("latest", anchor: .bottom)
            } label: { Label("Latest", systemImage: "arrow.down.to.line") }
        }
        .font(.callout).controlSize(.small).padding(8)
        .background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 9))
    }

    var body: some View {
        ScrollViewReader { proxy in
            VStack(spacing: 10) {
                bar(proxy)
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 14) {
                        ForEach(events.indices, id: \.self) { index in
                            TimelineRow(event: events[index], agent: agent, accent: accent,
                                        hit: current?.row == index ? current : nil)
                                .id(index)
                        }
                    }.padding(.trailing, 8).padding(.vertical, 4)
                    Color.clear.frame(height: 1).id("latest")
                }.defaultScrollAnchor(.bottom)
            }
            .task(id: query) {
                hits = []
                position = 0
                let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
                searching = !term.isEmpty
                guard searching else { return }
                try? await Task.sleep(for: .milliseconds(130))
                guard !Task.isCancelled else { return }
                let job = Task.detached(priority: .userInitiated) { [events] in
                    TimelineHit.find(term, in: events)
                }
                let matches = await withTaskCancellationHandler {
                    await job.value
                } onCancel: { job.cancel() }
                guard !Task.isCancelled else { return }
                hits = matches
                searching = false
                jump(0, proxy)
            }
        }
    }
}

private struct TimelineRow: View {
    let event: TimelineEvent
    let agent: String
    let accent: Color
    let hit: TimelineHit?
    @State private var expanded = false

    private func rendered(_ text: String, detail: Bool = false) -> Text {
        if let hit, hit.detail == detail { return hit.highlight(text) }
        return Text(verbatim: text)
    }

    private var user: Bool { event.kind == "user" }

    private var role: String {
        switch agent.lowercased() {
        case "modal": "Claude · Modal"
        case "session", "delulu", "cloud": "Assistant"
        case "agy": "agy"
        case "deepseek": "DeepSeek"
        default: agent.capitalized
        }
    }

    private var icon: String {
        switch event.kind {
        case "tools": "wrench.and.screwdriver"
        case "subagent": "person.2"
        default: "circle.dotted"
        }
    }

    @ViewBuilder private var stamp: some View {
        if !event.when.isEmpty {
            Text(verbatim: event.timestamp).font(.caption).monospacedDigit()
                .foregroundStyle(.secondary).lineLimit(1).help(event.when)
        }
    }

    private var summary: some View {
        HStack(spacing: 7) {
            Image(systemName: icon)
            rendered(event.text).lineLimit(2)
            Spacer(minLength: 4)
            stamp
        }.font(.callout).foregroundStyle(.secondary)
    }

    var body: some View {
        if user || event.kind == "assistant" {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Label(user ? "You" : role, systemImage: user ? "person.fill" : "sparkles")
                        .font(.callout.weight(.semibold)).foregroundStyle(user ? accent : .primary)
                    Spacer()
                    stamp
                }
                rendered(event.text).lineSpacing(3)
                    .frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled)
            }
            .padding(.horizontal, 12).padding(.vertical, user ? 11 : 4)
            .background(user ? accent.opacity(0.09) : Color.clear, in: RoundedRectangle(cornerRadius: 12))
        } else if event.kind == "tools" && !event.detail.isEmpty {
            DisclosureGroup(isExpanded: Binding(
                get: { expanded || hit?.detail == true }, set: { expanded = $0 }
            )) {
                if expanded || hit?.detail == true {
                    rendered(event.detail, detail: true).font(.system(.callout, design: .monospaced))
                        .lineSpacing(2).textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading).padding(.top, 5)
                }
            } label: { summary }
            .padding(.horizontal, 12)
        } else {
            summary.padding(.horizontal, 12)
        }
    }
}

import AppKit
import SwiftUI

struct Checkpoint: Decodable, Identifiable {
    struct Branch: Decodable, Identifiable {
        let destination, trace, created: String
        var id: String { trace }
    }

    let id, label, note, source, provider, project, created: String
    let branches: [Branch]

    var location: String {
        [provider, (project as NSString).lastPathComponent].filter { !$0.isEmpty }.joined(separator:" · ")
    }
}

struct CheckpointSheet: View {
    let source: String?
    let onBranch: (String, String) -> Void
    let onOpen: (String) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var points: [Checkpoint] = []
    @State private var selected: String?
    @State private var onlySource = false
    @State private var name = ""
    @State private var note = ""
    @State private var busy = false
    @State private var error = ""
    @State private var review = ""
    @State private var reviewedID: String?
    @State private var copied = false

    private var visible: [Checkpoint] {
        onlySource ? points.filter { $0.source == source } : points
    }
    private var current: Checkpoint? { visible.first { $0.id == selected } }

    private func update(_ inputs: [String:String]) async {
        busy = true
        error = ""
        defer { busy = false }
        let reply = await request(inputs)
        guard let rows = reply.checkpoints else {
            error = reply.error ?? "Could not read checkpoints."
            return
        }
        points = rows
        if let id = reply.id {
            name = ""
            note = ""
            selected = id
        } else if current == nil {
            selected = visible.first?.id
        }
    }

    private var sidebar: some View {
        VStack(alignment:.leading, spacing:12) {
            if let source {
                Text("Save the selected session").font(.headline)
                TextField("Checkpoint name", text:$name)
                TextField("Progress and next steps (optional)", text:$note, axis:.vertical)
                    .lineLimit(2...4)
                Button("Save checkpoint") {
                    let inputs = ["action":"checkpointCreate", "id":source, "label":name, "note":note]
                    Task { await update(inputs) }
                }.disabled(name.trimmingCharacters(in:.whitespacesAndNewlines).isEmpty)
                Divider()
                Picker("Scope", selection:$onlySource) {
                    Text("All projects").tag(false)
                    Text("This session").tag(true)
                }.pickerStyle(.segmented).labelsHidden()
                    .onChange(of:onlySource) { selected = visible.first?.id }
            } else {
                Text("Select a session in the library to save a new checkpoint or link a result.")
                    .foregroundStyle(.secondary).fixedSize(horizontal:false, vertical:true)
            }
            List(visible, selection:$selected) { point in
                VStack(alignment:.leading, spacing:4) {
                    Text(point.label).fontWeight(.medium).lineLimit(2)
                    Text(point.location).lineLimit(1)
                    Text(point.created.prefix(16).replacingOccurrences(of:"T", with:" "))
                        .font(.caption).foregroundStyle(.secondary)
                }.padding(.vertical,4).tag(point.id)
            }.listStyle(.sidebar)
            .overlay {
                if visible.isEmpty && !busy { Text("No checkpoints").foregroundStyle(.secondary) }
            }
        }.frame(width:245)
    }

    private func details(_ point: Checkpoint) -> some View {
        VStack(alignment:.leading, spacing:10) {
            Text(point.label).font(.title3.bold()).lineLimit(2)
            HStack {
                Text(point.location).lineLimit(1).help(point.project)
                Spacer()
                Button("Open source") { dismiss(); onOpen(point.source) }
            }
            Text("Saved \(point.created) · \(point.source.prefix(8))")
                .font(.caption).foregroundStyle(.secondary)
            Divider()
            HStack {
                Text("Results (\(point.branches.count))").font(.headline)
                Spacer()
                if let source, source != point.source {
                    let linked = point.branches.contains { $0.trace == source }
                    Button(linked ? "Session linked" : "Link selected session") {
                        Task { await update(["action":"checkpointLink", "id":point.id, "trace":source]) }
                    }.disabled(linked).help("Add the session selected in the library as a result.")
                }
            }
            if !point.branches.isEmpty {
                ScrollView {
                    VStack(alignment:.leading, spacing:6) {
                        ForEach(point.branches) { branch in
                            Button {
                                dismiss()
                                onOpen(branch.trace)
                            } label: {
                                Label("\(branch.destination) · \(branch.created.prefix(19)) · \(branch.trace.prefix(8))",
                                      systemImage:"arrow.up.right")
                            }.buttonStyle(.link)
                        }
                    }.frame(maxWidth:.infinity, alignment:.leading)
                }.frame(maxHeight:76)
            }
            Divider()
            Text("Handoff excerpt").font(.headline)
            Text("Remove private details before copying. Edits apply only to the clipboard. Branches use the saved excerpt.")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal:false, vertical:true)
            if reviewedID == point.id {
                TextEditor(text:$review).font(.body).onChange(of:review) { copied = false }
            } else {
                Spacer()
            }
            HStack {
                Button(copied ? "Copied" : "Copy handoff") {
                    NSPasteboard.general.clearContents()
                    copied = NSPasteboard.general.setString(review, forType:.string)
                }.disabled(reviewedID != point.id || review.isEmpty)
                Spacer()
                Button("Branch in composer") {
                    dismiss()
                    onBranch(point.id, point.label)
                }.buttonStyle(.borderedProminent)
            }
        }
        .task(id:point.id) {
            copied = false
            reviewedID = nil
            error = ""
            let reply = await request(["action":"checkpointPortable", "id":point.id])
            guard !Task.isCancelled, current?.id == point.id else { return }
            if let text = reply.text {
                review = text
                reviewedID = point.id
            } else { error = reply.error ?? "Unable to load excerpt." }
        }
    }

    var body: some View {
        VStack(alignment:.leading, spacing:16) {
            HStack {
                Label("Checkpoints", systemImage:"bookmark").font(.title2.bold())
                Spacer()
                if busy { ProgressView().controlSize(.small) }
                Button("Done") { dismiss() }.keyboardShortcut(.cancelAction)
            }
            HStack(alignment:.top, spacing:18) {
                sidebar
                Divider()
                if let point = current {
                    details(point)
                } else {
                    ContentUnavailableView("Choose a checkpoint", systemImage:"bookmark",
                        description:Text("Save the original request and recent messages to start new branches later."))
                }
            }.disabled(busy)
            if !error.isEmpty { Text(error).foregroundStyle(.red).textSelection(.enabled) }
        }.padding(24).frame(width:790, height:565)
        .task { await update(["action":"checkpoints"]) }
    }
}

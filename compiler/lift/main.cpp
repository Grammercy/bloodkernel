// SPDX-License-Identifier: GPL-2.0-only
#include <llvm/ADT/StringExtras.h>
#include <llvm/Config/llvm-config.h>
#include "function.h"
#include "data.h"
#include <llvm/IR/Verifier.h>
#include <llvm/IRReader/IRReader.h>
#include <llvm/Support/SourceMgr.h>
#include <llvm/Support/FileSystem.h>
#include <llvm/Support/xxhash.h>

using namespace bk;

static void save(StringRef path, StringRef text) {
    std::error_code ec;
    raw_fd_ostream out(path, ec, sys::fs::OF_None);
    if (ec) reject(ec.message());
    out << text;
    out.close();
    if (out.has_error()) reject("could not save " + path);
}

static void normalize(Module &module) {
    module.setModuleIdentifier("bloodkernel");
    for (auto &f : module) {
        for (auto &arg : f.args()) arg.setName("");
        for (auto &b : f) {
            b.setName("");
            for (auto &i : b) i.setName("");
        }
    }
}

static string withoutAsmOrder(StringRef text) {
    string filtered;
    filtered.reserve(text.size());
    while (!text.empty()) {
        auto [line, rest] = text.split('\n');
        text = rest;
        if (line.ltrim().starts_with("uselistorder ") && line.contains(" asm ")) continue;
        filtered += line;
        filtered += '\n';
    }
    return filtered;
}

int main(int argc, char **argv) {
    if (argc != 5 && argc != 6)
        reject("usage: lift input.bc output.blood output.abi object-name [canonical.ll]");
    LLVMContext context;
    SMDiagnostic diag;
    auto module = parseIRFile(argv[1], diag, context);
    if (!module) { diag.print("lift", errs()); return 1; }
    normalize(*module);
    if (verifyModule(*module, &errs())) reject("invalid module");
    string text;
    raw_string_ostream os(text);
    if (argc == 6) {
        module->print(os, nullptr);
        save(argv[5], text);
        text.clear();
    }
    module->print(os, nullptr, true);
    text = withoutAsmOrder(text);
    StringRef remaining(text);
    ModuleSlotTracker slots(module.get());
    Services services(slots);
    std::set<string> names;
    string source, abi;
    unsigned functions = 0, statements = 0, primitives = 0, blocks = 0;
    Initializers data(*module, slots);
    auto first = remaining.find("\ndefine ");
    auto preamble = first == StringRef::npos ? remaining.size() : first + 1;
    data.write(remaining.take_front(preamble), abi);
    if (first != StringRef::npos) {
        abi.pop_back();
        remaining = remaining.drop_front(first);
    } else {
        remaining = {};
    }
    for (auto &f : *module) {
        if (f.isDeclaration()) continue;
        auto start = remaining.find("\ndefine ");
        if (start == StringRef::npos) reject("missing definition " + f.getName());
        auto header = remaining.find('\n', start + 1);
        auto end = remaining.find("\n}\n", header);
        if (end == StringRef::npos) reject("unterminated function " + f.getName());
        abi += remaining.take_front(header + 1).str();
        FunctionWriter writer(f, slots, services, uniqueName(names, "k_" + identifier(f.getName())));
        auto [body, order] = remaining.slice(header + 1, end).split("; uselistorder directives\n");
        writer.write(body, source, abi);
        if (!order.empty()) abi += order.str() + "\n";
        ++functions;
        blocks += f.size();
        statements += f.getInstructionCount();
        primitives += writer.intrinsics();
        remaining = remaining.drop_front(end + 1);
    }
    if (remaining.contains("\ndefine ")) reject("untranslated function");
    abi += remaining.str();
#if LLVM_VERSION_MAJOR >= 23
    string header = "namespace unit_" + utohexstr(xxh3_64bits(StringRef(argv[4])), true) + "\n\n";
#else
    string header = "namespace unit_" + utohexstr(xxHash64(argv[4]), true) + "\n\n";
#endif
    save(argv[2], header + services.source() + data.data() + source);
    save(argv[3], "BLOOD-KERNEL-5\n" + services.abi() + "@IR\n" + abi);
    outs() << functions << " " << blocks << " " << statements << " " << primitives << " " << services.size() << " " << data.count() << " " << data.countValues() << "\n";
}

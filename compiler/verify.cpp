// SPDX-License-Identifier: GPL-2.0-only
#include <llvm/ADT/StringExtras.h>
#include <llvm/AsmParser/Parser.h>
#include <llvm/IR/Module.h>
#include <llvm/IR/Verifier.h>
#include <llvm/Support/MemoryBuffer.h>
#include <llvm/Support/SourceMgr.h>
#include <llvm/Support/raw_ostream.h>

using namespace llvm;

static StringRef withoutPreds(StringRef line) {
    if (!line.empty() && isDigit(line.front())) {
        auto [label, tail] = line.split(':');
        if (tail.ltrim().starts_with("; preds = ")) return label;
    }
    return line;
}

int main(int argc, char **argv) {
    if (argc != 3) { errs() << "usage: verify canonical.ll translated.ll\n"; return 2; }
    LLVMContext context;
    SMDiagnostic diag;
    auto module = parseAssemblyFile(argv[2], diag, context);
    if (!module) { diag.print("verify", errs()); return 1; }
    if (verifyModule(*module, &errs())) return 1;
    module->setModuleIdentifier("bloodkernel");
    auto reference = MemoryBuffer::getFile(argv[1]);
    if (!reference) { errs() << reference.getError().message() << '\n'; return 1; }
    std::string printed;
    raw_string_ostream output(printed);
    module->print(output, nullptr);
    StringRef a = reference.get()->getBuffer(), b(printed);
    for (size_t line = 1; !a.empty() || !b.empty(); ++line) {
        auto [expected, left] = a.split('\n');
        auto [actual, right] = b.split('\n');
        if (withoutPreds(expected) != withoutPreds(actual)) {
            errs() << "canonical LLVM mismatch at line " << line << "\nexpected: "
                   << expected.take_front(480) << "\nreceived: " << actual.take_front(480) << '\n';
            return 1;
        }
        a = left;
        b = right;
    }
}

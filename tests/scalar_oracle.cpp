// SPDX-License-Identifier: GPL-2.0-only
#include "../compiler/lift/types.h"
#include <llvm/Bitcode/BitcodeReader.h>
#include <llvm/IR/CFG.h>
#include <llvm/IR/DebugInfo.h>
#include <llvm/IR/Verifier.h>
#include <llvm/Support/MemoryBuffer.h>
#include <zstd.h>
#include <iostream>

using namespace bk;

static bool supported(Type *t) {
    return scalar(t) || t->isIntegerTy(1);
}

static bool eligible(Function &f) {
    if (f.isVarArg() || !supported(f.getReturnType()) || f.arg_size() > 8)
        return false;
    for (auto &arg : f.args())
        if (!supported(arg.getType())) return false;
    std::set<BasicBlock *> visited;
    for (auto &block : f) {
        visited.insert(&block);
        for (auto *succ : successors(&block))
            if (visited.contains(succ) && f.getName() != "int_pow") return false;
        for (auto &ins : block) {
            if (!isa<BinaryOperator, CastInst, ICmpInst, SelectInst, PHINode,
                     BranchInst, ReturnInst, SwitchInst>(ins)) return false;
            if (!ins.getType()->isVoidTy() && !supported(ins.getType())) return false;
            if (ins.isIntDivRem()) return false;
            for (auto *v : ins.operand_values()) {
                if (!isa<ConstantInt, BasicBlock, Instruction, Argument>(v)) return false;
            }
            if (ins.isShift()) {
                auto *n = dyn_cast<ConstantInt>(ins.getOperand(1));
                if (!n || n->getZExtValue() >= ins.getType()->getIntegerBitWidth()) return false;
            }
        }
    }
    return true;
}

static std::unique_ptr<Module> readCaptured(StringRef file, LLVMContext &ctx) {
    auto input = MemoryBuffer::getFile(file, false, false);
    if (!input) reject(input.getError().message());
    auto bytes = input.get()->getBuffer();
    auto size = ZSTD_getFrameContentSize(bytes.data(), bytes.size());
    if (size > (1ULL << 31)) reject("unexpected bitcode size");
    string buffer(size, '\0');
    if (ZSTD_decompress(buffer.data(), size, bytes.data(), bytes.size()) != size)
        reject("could not decompress " + file);
    auto loaded = parseBitcodeFile(MemoryBufferRef(buffer, file), ctx);
    if (!loaded) reject(llvm::toString(loaded.takeError()));
    StripDebugInfo(**loaded);
    return std::move(*loaded);
}

static void reference(Function &fn, StringRef name) {
    fn.setName(name);
    fn.setAttributes(AttributeList());
    fn.setDLLStorageClass(GlobalValue::DefaultStorageClass);
    fn.setLinkage(GlobalValue::ExternalLinkage);
    fn.setVisibility(GlobalValue::DefaultVisibility);
    fn.setCallingConv(CallingConv::C);
    fn.setDSOLocal(false);
    fn.setComdat(nullptr);
    fn.setSection("");
    fn.clearMetadata();
    for (auto &block : fn) {
        for (auto &ins : block) {
            ins.dropUnknownNonDebugMetadata();
        }
    }
    if (verifyFunction(fn, &errs())) reject("invalid scalar reference");
    fn.print(outs());
    outs() << "\n";
}

int main() {
    std::map<string, std::map<string, string>> wanted;
    string line;
    while (std::getline(std::cin, line)) {
        auto [file, fields] = StringRef(line).split('\t');
        auto [symbol, name] = fields.split('\t');
        if (name.empty()) reject("invalid scalar manifest");
        wanted[file.str()][symbol.str()] = name.str();
    }
    for (auto &[path, requests] : wanted) {
        LLVMContext context;
        auto module = readCaptured(path, context);
        std::set<string> names;
        for (auto &f : *module) {
            if (f.isDeclaration()) continue;
            auto key = uniqueName(names, "k_" + identifier(f.getName()));
            auto it = requests.find(key);
            if (it != requests.end() && eligible(f)) reference(f, it->second);
        }
    }
}

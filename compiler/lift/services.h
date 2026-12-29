// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "types.h"
#include <llvm/IR/DebugInfoMetadata.h>
#include <llvm/IR/DebugProgramInstruction.h>

namespace bk {
class Services {
    ModuleSlotTracker &slots;
    std::set<string> names;
    std::unordered_map<string, string> bindings;
    std::unordered_map<string, unsigned> counters;
    std::unordered_map<const Value *, string> localNames;
    string declarations, rules, assembly;

    string intern(const string &stem, const string &pattern, const string &result,
                  const std::vector<string> &parameters, const string &constantType = {}) {
        if (pattern.find_first_of("\t\n\r") != string::npos || pattern.find("<badref>") != string::npos)
            reject("invalid intrinsic: " + pattern);
        string sig;
        for (size_t i = 0; i < parameters.size(); ++i) {
            if (i) sig += ", ";
            sig += "a" + to_string(i) + ": " + parameters[i];
        }
        string key = constantType + "\t" + result + "\t" + sig + "\t" + pattern;
        auto [it, inserted] = bindings.try_emplace(key);
        if (!inserted) return it->second;
        auto &next = counters[stem];
        string name;
        do {
            ++next;
            name = next == 1 ? stem : stem + "_" + to_string(next);
        } while (!names.insert(name).second);
        it->second = name;
        declarations += "    fn " + name + "(" + sig + ")";
        if (result != "()") declarations += " -> " + result;
        declarations += " = \"bk_" + name + "\"\n";
        if (name.starts_with("asm_")) {
            StringRef raw(pattern);
            size_t prefix = raw.find(" asm ");
            size_t start = raw.find('"', prefix);
            size_t end = raw.find('"', start + 1);
            if (prefix == StringRef::npos || start == StringRef::npos || end == StringRef::npos)
                reject("missing assembly template");
            assembly += "pub const text_" + name + ": str = " + assemblyLiteral(raw.slice(start + 1, end)) + "\n";
            rules += "@A\t" + name + "\t" + raw.take_front(start + 1).str() + "\x1e" + raw.drop_front(end).str() + "\n";
        } else {
            if (!constantType.empty()) rules += "@C\t" + constantType + "\t";
            rules += name + "\t" + pattern + "\n";
        }
        return name;
    }

    static string operationName(const Instruction &i) {
        if (auto *call = dyn_cast<CallBase>(&i)) {
            if (auto *fn = call->getCalledFunction())
                return "call_" + identifier(fn->getName());
            if (auto *a = dyn_cast<InlineAsm>(call->getCalledOperand())) {
                string base = isa<CallBrInst>(call) ? "asm_goto_" : "asm_";
                return base + identifier(a->getAsmString()).substr(0, 28);
            }
            return "call_indirect";
        }
        if (auto *p = dyn_cast<GetElementPtrInst>(&i))
            return "offset_" + identifier(spelling(p->getSourceElementType()));
        if (auto *p = dyn_cast<AllocaInst>(&i))
            return "stack_" + identifier(spelling(p->getAllocatedType()));
        if (auto *p = dyn_cast<LoadInst>(&i))
            return string(p->isVolatile() ? "read_volatile_" : "read_") + identifier(spelling(p->getType()));
        if (auto *p = dyn_cast<StoreInst>(&i))
            return string(p->isVolatile() ? "write_volatile_" : "write_") + identifier(spelling(p->getValueOperand()->getType()));
        if (auto *p = dyn_cast<AtomicRMWInst>(&i))
            return "atomic_" + AtomicRMWInst::getOperationName(p->getOperation()).str();
        return string("op_") + i.getOpcodeName() + "_" + identifier(spelling(i.getType()));
    }

public:
    explicit Services(ModuleSlotTracker &tracker) : slots(tracker) {}
    void enter(Function &f) {
        slots.incorporateFunction(f);
        localNames.clear();
        if (!f.getSubprogram()) return;
        for (auto &block : f) for (auto &ins : block) {
            for (auto &record : ins.getDbgRecordRange()) {
                auto *r = dyn_cast<DbgVariableRecord>(&record);
                if (!r || !r->isDbgValue() || r->getNumVariableLocationOps() != 1 ||
                    r->getExpression()->getNumElements() || r->getDebugLoc().getInlinedAt()) continue;
                auto *v = r->getValue();
                auto *var = r->getVariable();
                if (!isa_and_nonnull<Instruction, Argument>(v) || var->getName().empty() ||
                    var->getScope()->getSubprogram() != f.getSubprogram()) continue;
                auto hint = identifier(var->getName());
                auto [it, inserted] = localNames.try_emplace(v, hint);
                if (!inserted && it->second != hint) it->second.clear();
            }
        }
    }
    string local(const Value *v) {
        auto name = "v" + to_string(slot(slots, v));
        auto it = localNames.find(v);
        if (it != localNames.end() && !it->second.empty()) name += "_" + it->second;
        return name;
    }
    unsigned size() const { return names.size(); }
    string abi() const {
        string abi = rules;
        StringRef next(declarations);
        while (!next.empty()) {
            auto [line, rest] = next.split('\n');
            abi += "@S\t" + line.trim().str() + "\n";
            next = rest;
        }
        return abi;
    }
    string source() const {
        if (declarations.empty()) return "";
        return (assembly.empty() ? "" : assembly + "\n") + "extern service Kernel {\n" + declarations + "}\n\n";
    }
    string value(const Value *v) {
        if (isa<Instruction>(v) || isa<Argument>(v)) return local(v);
        if (auto *n = dyn_cast<ConstantInt>(v)) {
            if (n->getBitWidth() == 1) return n->isOne() ? "true" : "false";
            if (scalar(v->getType())) return decimal(*n) + bloodType(v->getType());
        }
        if (!isa<Constant>(v)) reject("unknown value " + readValue(v, slots));
        string repr = readValue(v, slots);
        string stem = isa<GlobalValue>(v) ? "addr_" + identifier(v->getName()) :
            "const_" + identifier(repr).substr(0, 40);
        auto name = intern(stem, repr, bloodType(v->getType()), {}, spelling(v->getType()));
        return "Kernel." + name + "()";
    }

#if LLVM_VERSION_MAJOR >= 23
    string emit(Instruction &i) {
#else
    string emit(const Instruction &i) {
#endif
        std::vector<std::unique_ptr<Argument>> holes;
        std::vector<const Value *> actual;
        std::unique_ptr<Instruction, ValueDeleter> proto(i.clone());
        auto *call = dyn_cast<CallBase>(&i);
        for (const Use &u : i.operands()) {
            auto *v = u.get();
            if (isa<BasicBlock>(v) || isa<InlineAsm>(v) || isa<MetadataAsValue>(v)) continue;
            if (call && call->isCallee(&u) && isa<Function>(v)) continue;
            auto param = std::make_unique<Argument>(v->getType(), "bkArg" + to_string(actual.size()) + "x");
            proto->setOperand(u.getOperandNo(), param.get());
            holes.push_back(std::move(param));
            actual.push_back(v);
        }
        if (!i.getType()->isVoidTy()) proto->setName("bkResult");
        string printed;
        raw_string_ostream os(printed);
#if LLVM_VERSION_MAJOR >= 23
        auto *block = i.getParent();
        proto->insertInto(block, block->end());
        proto->print(os, slots);
        proto->removeFromParent();
#else
        proto->print(os, slots);
#endif
        StringRef text = StringRef(printed).trim();
        if (!i.getType()->isVoidTy() && !text.consume_front("%bkResult = "))
            reject("unexpected result in " + printed);
        if (isa<CallBrInst>(i)) text = text.split("\n").first;
        if (isa<IndirectBrInst>(i)) text = text.split(", [").first;
        text = text.take_front(annotationOffset(text)).rtrim();
        string pattern, arguments;
        std::vector<string> parameters;
        while (true) {
            size_t start = text.find("%bkArg");
            if (start == StringRef::npos) break;
            pattern += text.take_front(start).str();
            pattern += '\t';
            text = text.drop_front(start + 6);
            unsigned n;
            if (text.consumeInteger(10, n) || !text.consume_front("x") || n >= actual.size())
                reject("invalid parameter placeholder in " + printed);
            if (!arguments.empty()) arguments += ", ";
            arguments += value(actual[n]);
            parameters.push_back(bloodType(actual[n]->getType()));
        }
        pattern += text.str();
        if (parameters.size() != actual.size())
            reject("lost kernel intrinsic operand in " + printed);
        for (char &c : pattern) if (c == '\t') c = '\x1f';
        auto name = intern(operationName(i), pattern, bloodType(i.getType()), parameters);
        return "Kernel." + name + "(" + arguments + ")";
    }

    void jumpIndex() {
        if (names.insert("jump_index").second)
            declarations += "    fn jump_index() -> u32 = \"bk_jump_index\"\n";
    }
};
}

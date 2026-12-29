// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "services.h"

namespace bk {
struct Record {
    string debug;
    string operation;
};

inline std::vector<Record> splitFunction(StringRef body) {
    std::vector<Record> result;
    string debug;
    while (!body.empty()) {
        auto [line, rest] = body.split('\n');
        body = rest;
        if (line.ltrim().starts_with("#dbg_")) {
            debug += line.str() + "\n";
        } else if (line.starts_with("  ") && line.size() > 2 && line[2] != ' ' && line[2] != ']') {
            result.push_back({std::move(debug), line.trim().str()});
            debug.clear();
        } else if (line.starts_with("  ") && !line.trim().empty()) {
            if (result.empty()) reject("instruction continuation without a definition");
            result.back().operation += " " + line.trim().str();
        }
    }
    if (!debug.empty()) reject("dangling debug record");
    return result;
}

inline string optimizationFlags(StringRef op) {
    if (op.starts_with("%")) op = op.split(" = ").second;
    op = op.split(' ').second;
    string flags;
    while (!op.empty()) {
        auto [word, rest] = op.split(' ');
        if (word != "nuw" && word != "nsw" && word != "disjoint" && word != "exact"
            && word != "nneg" && word != "samesign") break;
        flags += " " + word.str();
        op = rest;
    }
    return flags;
}

class FunctionWriter {
    Function &f;
    ModuleSlotTracker &slots;
    Services &k;
    std::string name;
    bool loop;
    std::set<const Value *> shared;
    std::vector<const Value *> locals;
    string code, signature, rows, indent;
    string current;
    string flags;
    unsigned primitiveCount = 0;

    string id(const Value *v) { return to_string(slot(slots, v)); }
    string val(const Value *v) { return k.value(v); }
    string type(const Value *v) { return bloodType(v->getType()); }
    string label(const BasicBlock *b) { return "continue(" + id(b) + ", " + current + ")"; }

    string expression(Instruction &i) {
        auto args = [&](StringRef op) {
            return val(i.getOperand(0)) + " " + op.str() + " " + val(i.getOperand(1));
        };
        auto *t = i.getType();
        if (scalar(t)) {
            switch (i.getOpcode()) {
                case Instruction::Add: return args("+");
                case Instruction::Sub: return args("-");
                case Instruction::Mul: return args("*");
                case Instruction::UDiv: return args("/");
                case Instruction::URem: return args("%");
                case Instruction::And: return args("&");
                case Instruction::Or: return args("|");
                case Instruction::Xor: return args("^");
                case Instruction::Shl: return args("<<");
                case Instruction::LShr: return args(">>");
                case Instruction::ZExt:
                case Instruction::Trunc:
                    if (scalar(i.getOperand(0)->getType()))
                        return val(i.getOperand(0)) + ".to_" + type(&i) + "()";
                    break;
            }
        }
        if (t->isIntegerTy(1)) {
            switch (i.getOpcode()) {
                case Instruction::And: return args("&&");
                case Instruction::Or: return args("||");
                case Instruction::Xor: return args("!=");
            }
        }
        if (auto *cmp = dyn_cast<ICmpInst>(&i)) {
            auto *arg = i.getOperand(0)->getType();
            if (scalar(arg) || arg->isPointerTy() || arg->isIntegerTy(1)) {
                if (cmp->getPredicate() == CmpInst::ICMP_EQ) return args("==");
                if (cmp->getPredicate() == CmpInst::ICMP_NE && !arg->isIntegerTy(1)) return args("!=");
            }
            if (scalar(arg)) {
                string cast;
                if (cmp->isSigned()) cast = ".to_i" + to_string(arg->getIntegerBitWidth()) + "()";
                string symbol;
                switch (cmp->getPredicate()) {
                    case CmpInst::ICMP_SGT: case CmpInst::ICMP_UGT: symbol = ">"; break;
                    case CmpInst::ICMP_SGE: case CmpInst::ICMP_UGE: symbol = ">="; break;
                    case CmpInst::ICMP_SLT: case CmpInst::ICMP_ULT: symbol = "<"; break;
                    case CmpInst::ICMP_SLE: case CmpInst::ICMP_ULE: symbol = "<="; break;
                    default: reject("unexpected integer comparison");
                }
                return val(i.getOperand(0)) + cast + " " + symbol + " " + val(i.getOperand(1)) + cast;
            }
        }
        if (auto *s = dyn_cast<SelectInst>(&i); s && s->getCondition()->getType()->isIntegerTy(1)) {
            return "if " + val(s->getCondition()) + " { " + val(s->getTrueValue()) +
                   " } else { " + val(s->getFalseValue()) + " }";
        }
        flags.clear();
        ++primitiveCount;
        return k.emit(i);
    }

    void assign(const Value *v, const string &expr) {
        code += indent;
        if (!v->getType()->isVoidTy()) {
            auto var = k.local(v);
            code += shared.contains(v) ? var : "let " + var + ": " + type(v);
            code += " = ";
        }
        code += expr + "\n";
    }

    void phi(PHINode &p) {
        code += indent + "let t" + id(&p) + ": " + type(&p) + " = match prev { ";
        std::map<BasicBlock *, unsigned> seen;
        string order;
        for (unsigned n = 0; n < p.getNumIncomingValues(); ++n) {
            auto *from = p.getIncomingBlock(n);
            auto [at, fresh] = seen.try_emplace(from, seen.size());
            if (!order.empty()) order += ",";
            order += to_string(at->second);
            if (fresh) code += id(from) + " => " + val(p.getIncomingValue(n)) + ", ";
        }
        if (seen.size() < p.getNumIncomingValues()) flags = "repeat " + order;
        code += "_ => " + zero(p.getType()) + " }\n";
    }

    void emitSwitch(SwitchInst &s) {
        code += indent + "match " + val(s.getCondition()) + " {\n";
        for (const auto &arm : s.cases()) {
            auto *key = arm.getCaseValue();
            string pattern = key->getBitWidth() == 1 ? val(key) : decimal(*key);
            code += indent + "    " + pattern + " => " + label(arm.getCaseSuccessor()) + "\n";
        }
        code += indent + "    _ => " + label(s.getDefaultDest()) + "\n" + indent + "}\n";
    }

    void emitTransfer(Instruction &i) {
        const unsigned count = i.getNumSuccessors();
        if (!count) reject("indirect transfer without successors");
        k.jumpIndex();
        code += indent + "match Kernel.jump_index() {\n";
        for (unsigned n = 0; n < count; ++n) {
            auto arm = n + 1 == count ? "_" : to_string(n);
            code += indent + "    " + arm + " => " + label(i.getSuccessor(n)) + "\n";
        }
        code += indent + "}\n";
    }

    void emit(Instruction &i) {
        if (auto *p = dyn_cast<PHINode>(&i)) {
            phi(*p);
        } else if (auto *br = dyn_cast<BranchInst>(&i)) {
            code += indent;
            if (br->isUnconditional()) code += label(br->getSuccessor(0));
            else code += "if " + val(br->getCondition()) + " { " + label(br->getSuccessor(0))
                      + " } else { " + label(br->getSuccessor(1)) + " }";
            code += "\n";
        } else if (auto *s = dyn_cast<SwitchInst>(&i)) {
            emitSwitch(*s);
        } else if (auto *r = dyn_cast<ReturnInst>(&i)) {
            code += indent + "return";
            if (r->getReturnValue()) code += " " + val(r->getReturnValue());
            code += "\n";
        } else if (isa<UnreachableInst>(i)) {
            code += indent + "assert false; return";
            if (!f.getReturnType()->isVoidTy()) code += " " + zero(f.getReturnType());
            code += "\n";
        } else {
            assign(&i, expression(i));
            if (isa<CallBrInst>(i) || isa<IndirectBrInst>(i)) emitTransfer(i);
            else if (i.isTerminator()) reject("unsupported terminator " + Twine(i.getOpcodeName()));
        }
    }

    string declarations() {
        string out;
        size_t chunk = locals.size() < 192 ? 1 : std::max<size_t>(16, (locals.size() + 127) / 128);
        for (size_t start = 0; start < locals.size(); start += chunk) {
            size_t end = std::min(locals.size(), start + chunk);
            if (end == start + 1) {
                auto *v = locals[start];
                out += "    let " + k.local(v) + ": " + type(v) + " = " + zero(v->getType()) + "\n";
                continue;
            }
            string names, values;
            for (size_t j = start; j < end; ++j) {
                auto *v = locals[j];
                if (j != start) { names += ", "; values += ", "; }
                names += k.local(v);
                values += v->getType()->isIntegerTy(1) ? "false" : "0" + type(v);
            }
            out += "    let (" + names + ") = (" + values + ")\n";
        }
        return out;
    }

    void declare(const Value *v, bool hoist = false) {
        signature += "\t" + spelling(v->getType());
        if (!isa<Instruction>(v)) return;
        auto *i = cast<Instruction>(v);
        if (i->getType()->isVoidTy()) reject("void value in slot table");
        if (hoist || llvm::any_of(v->users(), [&](auto *use) {
                auto *user = dyn_cast<Instruction>(use);
                return user && (user->getParent() != i->getParent() || isa<PHINode>(user));
            })) {
            shared.insert(v);
            locals.push_back(v);
        }
    }

public:
    FunctionWriter(Function &func, ModuleSlotTracker &tracker, Services &services, string symbol)
        : f(func), slots(tracker), k(services), name(std::move(symbol)), loop(f.size() > 1) {}
    void write(StringRef body, string &source, string &abi) {
        k.enter(f);
        signature = "@F\t" + name + "\t" + spelling(f.getReturnType());
        string head = "@overflow(wrap)\npub fn " + name + "(";
        for (auto &arg : f.args()) {
            declare(&arg);
            if (arg.getArgNo()) head += ", ";
            head += k.local(&arg) + ": " + type(&arg);
        }
        head += ")";
        if (!f.getReturnType()->isVoidTy()) head += " -> " + bloodType(f.getReturnType());
        auto instructions = splitFunction(body);
        size_t n = 0;
        if (loop) {
            auto entry = id(&f.getEntryBlock());
            code = "    loop (pc: u32 = " + entry + ", prev: u32 = " + entry + ") {\n        match pc {\n";
        }
        indent = loop ? "                " : "    ";
        for (auto &b : f) {
            declare(&b);
            current = id(&b);
            if (loop) code += "            " + current + " => {\n";
            bool first = true;
            bool hoist = b.size() >= 256 && llvm::count_if(b, [](const Instruction &i) {
                return !i.getType()->isVoidTy();
            }) >= 256;
            for (auto &i : b) {
                if (!i.getType()->isVoidTy()) declare(&i, hoist);
                if (n >= instructions.size()) reject("truncated instruction list for " + name);
                auto &record = instructions[n++];
                auto start = annotationOffset(record.operation);
                auto suffix = record.operation.substr(start);
                flags = optimizationFlags(record.operation);
                if (first && !isa<PHINode>(i)) {
                    for (auto &p : b.phis()) assign(&p, "t" + id(&p));
                    first = false;
                }
                emit(i);
                rows += record.debug + "@I\t" + flags + "\t" + suffix + "\n";
            }
            if (loop) code += "            }\n";
        }
        if (n != instructions.size()) reject("excess instruction records for " + name);
        if (loop) {
            code += "            _ => { assert false; return";
            if (!f.getReturnType()->isVoidTy()) code += " " + zero(f.getReturnType());
            code += " }\n        }\n    }\n";
        }
        if (code.find("Kernel.") != string::npos) head += " needs { Kernel }";
        source += head + " {\n" + declarations() + code + "}\n\n";
        abi += signature + "\n" + rows + "@E\n";
    }
    unsigned intrinsics() const { return primitiveCount; }
};
}

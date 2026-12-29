// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include <llvm/ADT/SmallString.h>
#include <llvm/IR/Constants.h>
#include <llvm/IR/Function.h>
#include <llvm/IR/InlineAsm.h>
#include <llvm/IR/Instructions.h>
#include <llvm/IR/Module.h>
#include <llvm/IR/ModuleSlotTracker.h>
#include <llvm/Support/raw_ostream.h>
#include <cctype>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <unordered_map>
#include <vector>

namespace bk {
using namespace llvm;
using std::string;
using std::to_string;

[[noreturn]] inline void reject(const Twine &message) {
    errs() << "lift: " << message << '\n';
    std::exit(1);
}

inline string spelling(Type *t) {
    string out;
    raw_string_ostream os(out);
    t->print(os, false, true);
    return out;
}

inline bool scalar(Type *t) {
    return t->isIntegerTy(8) || t->isIntegerTy(16) ||
           t->isIntegerTy(32) || t->isIntegerTy(64);
}

inline string bloodType(Type *t) {
    if (t->isVoidTy()) return "()";
    if (t->isIntegerTy(1)) return "bool";
    if (scalar(t)) return "u" + to_string(t->getIntegerBitWidth());
    if (t->isIntegerTy() && t->getIntegerBitWidth() < 32) return "u32";
    return "u64";
}

inline string assemblyLiteral(StringRef text) {
    string result = "\"";
    while (!text.empty()) {
        if (text.consume_front("\\\\")) result += "\\x5C";
        else if (text.consume_front("\\0A")) result += "\\n";
        else if (text.consume_front("\\09")) result += "\\t";
        else if (text.consume_front("\\")) {
            if (text.size() < 2 || !std::isxdigit(text[0]) || !std::isxdigit(text[1]))
                reject("invalid LLVM assembly escape");
            result += "\\x" + text.take_front(2).str();
            text = text.drop_front(2);
        } else {
            if (text.front() == '$') result += '$';
            if (text.front() == '"') reject("unescaped quote in assembler literal");
            result += text.front();
            text = text.drop_front();
        }
    }
    return result + "\"";
}

inline string zero(Type *t) {
    if (t->isVoidTy()) return "";
    return t->isIntegerTy(1) ? "false" : "0";
}

inline string identifier(StringRef raw) {
    string name;
    for (unsigned char c : raw) {
        if (std::isalnum(c)) name += std::tolower(c);
        else if (!name.empty() && name.back() != '_') name += '_';
        if (name.size() == 100) break;
    }
    if (!name.empty() && name.back() == '_') name.pop_back();
    return name.empty() ? "anon" : name;
}

inline string uniqueName(std::set<string> &used, const string &base) {
    if (used.insert(base).second) return base;
    for (unsigned n = 2;; ++n) {
        auto name = base + "_" + to_string(n);
        if (used.insert(name).second) return name;
    }
}

inline string decimal(const ConstantInt &constant) {
    SmallString<32> buffer;
    constant.getValue().toStringUnsigned(buffer);
    return buffer.str().str();
}

inline string readValue(const Value *v, ModuleSlotTracker &slots) {
    string s;
    raw_string_ostream os(s);
    v->printAsOperand(os, false, slots);
    return s;
}

inline int slot(ModuleSlotTracker &slots, const Value *v) {
    int n = slots.getLocalSlot(v);
    if (n < 0) reject("missing local slot for " + readValue(v, slots));
    return n;
}

inline size_t annotationOffset(StringRef text) {
    bool quoted = false;
    int nesting = 0;
    for (size_t i = 0; i + 2 < text.size(); ++i) {
        char c = text[i];
        if (c == '"') quoted = !quoted;
        if (quoted) continue;
        if (c == '(' || c == '[' || c == '{' || c == '<') ++nesting;
        if (c == ')' || c == ']' || c == '}' || c == '>') --nesting;
        if (!nesting && c == ',' && text[i+1] == ' ' && text[i+2] == '!') return i;
    }
    return text.size();
}
}

// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "types.h"

namespace bk {
class Initializers {
    struct Field {
        string kind, type, value;
    };
    ModuleSlotTracker &slots;
    std::unordered_map<string, GlobalValue *> definitions;
    std::set<string> used;
    std::vector<Field> fields;
    string source;
    unsigned globals = 0;
    unsigned values = 0;
    unsigned assembly = 0;
    bool hasFill = false;
    unsigned char hex(unsigned digit) { return "0123456789ABCDEF"[digit]; }

    static string quoted(StringRef bytes) {
        string result = "\"";
        for (unsigned char byte : bytes) {
            if (byte == '$') result += "$$";
            else if (byte < 0x20 || byte >= 0x7f || byte == '"' || byte == '\\' || byte == ',') {
                result += "\\x";
                result += "0123456789ABCDEF"[byte >> 4];
                result += "0123456789ABCDEF"[byte & 15];
            } else result += byte;
        }
        return result + "\"";
    }

    string field(string kind, string type, string value) {
        fields.push_back({std::move(kind), std::move(type), std::move(value)});
        return "\x1f";
    }

    string bytes(StringRef data) {
        if (llvm::all_of(data, [](unsigned char c) { return c < 128; }))
            return field("s" + to_string(data.size()), "str", quoted(data));
        string digits;
        digits.reserve(data.size() * 2);
        for (unsigned char c : data) {
            digits += hex(c >> 4);
            digits += hex(c & 15);
        }
        return field("h" + to_string(data.size()), "str", "\"" + digits + "\"");
    }

    string symbol(StringRef name) {
        if (!name.starts_with("@")) reject("invalid symbol " + name);
        if (name.starts_with("@\"") && name.ends_with("\""))
            return field("escaped", "str", quoted(name.drop_front(2).drop_back()));
        return field("ref", "str", quoted(name.drop_front()));
    }

    string relocation(const Constant *c) {
        if (auto *expr = dyn_cast<ConstantExpr>(c); expr && expr->getOpcode() == Instruction::IntToPtr) {
            auto *bits = expr->getOperand(0);
            if (isa<ConstantInt>(bits)) {
                return "inttoptr (" + spelling(bits->getType()) + " " + value(bits) +
                       " to " + spelling(expr->getType()) + ")";
            }
        }
        string original = readValue(c, slots);
        StringRef text(original);
        string result;
        while (!text.empty()) {
            auto at = text.find('@');
            if (at == StringRef::npos) break;
            result += text.take_front(at);
            text = text.drop_front(at);
            size_t length = 1;
            if (text.starts_with("@\"")) {
                auto end = text.find('"', 2);
                if (end == StringRef::npos) reject("unclosed symbol in " + original);
                length = end + 1;
            } else {
                while (length < text.size() &&
                       (std::isalnum(static_cast<unsigned char>(text[length])) ||
                        StringRef("-$._").contains(text[length]))) ++length;
            }
            result += symbol(text.take_front(length));
            text = text.drop_front(length);
        }
        return result + text.str();
    }

    string value(const Constant *c) {
        auto *t = c->getType();
        if (auto *n = dyn_cast<ConstantInt>(c)) {
            if (t->isIntegerTy(1)) return field("bool", "bool", n->isOne() ? "true" : "false");
            if (scalar(t)) return field(bloodType(t), bloodType(t), decimal(*n));
            return field("wide", "str", quoted(decimal(*n)));
        }
        if (auto *fp = dyn_cast<ConstantFP>(c)) {
            auto *bits = ConstantInt::get(t->getContext(), fp->getValueAPF().bitcastToAPInt());
            return "bitcast (" + spelling(bits->getType()) + " " + value(bits) +
                   " to " + spelling(t) + ")";
        }
        if (isa<ConstantAggregateZero, UndefValue>(c)) {
            hasFill = true;
            return field("fill", "Fill", isa<PoisonValue>(c) ? "Fill.poison" :
                         isa<UndefValue>(c) ? "Fill.undefined" : "Fill.zero");
        }
        if (isa<GlobalValue>(c)) return symbol(readValue(c, slots));
        if (isa<ConstantExpr>(c) || isa<BlockAddress>(c)) return relocation(c);
        if (auto *array = dyn_cast<ConstantDataArray>(c); array && array->isString())
            return bytes(array->getAsString());
        if (isa<ConstantPointerNull>(c)) return field("null", "u64", "0");
        if (isa<ConstantAggregate>(c) || isa<ConstantDataSequential>(c)) {
            auto *st = dyn_cast<StructType>(t);
            size_t n = st ? st->getNumElements() :
                (t->isArrayTy() ? t->getArrayNumElements() : cast<FixedVectorType>(t)->getNumElements());
            string result = st ? (st->isPacked() ? "<{ " : "{ ") : (t->isArrayTy() ? "[" : "<");
            for (unsigned i = 0; i < n; ++i) {
                auto *item = c->getAggregateElement(i);
                if (!item) reject("missing aggregate element");
                if (i) result += ", ";
                result += spelling(item->getType()) + " " + value(item);
            }
            result += st ? (st->isPacked() ? " }>" : " }") : (t->isArrayTy() ? "]" : ">");
            return result;
        }
        reject("unexpected static value " + readValue(c, slots));
    }

    void declarations(const string &stem, string &abi) {
        const auto base = uniqueName(used, "init_" + identifier(stem));
        for (size_t i = 0; i < fields.size();) {
            const auto name = i == 0 ? base : uniqueName(used, base + "_at_" + to_string(i));
            auto &first = fields[i];
            size_t limit = i + 1;
            while (limit < fields.size() && first.type != "str" &&
                   fields[limit].kind == first.kind && fields[limit].value == first.value) ++limit;
            if (limit - i >= 16) {
                auto count = to_string(limit - i);
                abi += "@R\t" + name + "\t" + first.kind + "\t" + count + "\n";
                source += "pub const " + name + ": [" + first.type + "; " + count + "] = ["
                          + first.value + "; " + count + "]\n";
                i = limit;
                continue;
            }
            auto end = std::min(i + 32, fields.size());
            while (end < fields.size() && end - i < 128 && fields[end].type == first.type &&
                   fields[end].type != "str" && fields[end].value != fields[end-1].value) ++end;
            bool same = true;
            string vals, types;
            abi += "@D\t" + name;
            for (size_t j = i; j < end; ++j) {
                auto &f = fields[j];
                if (i != j) { vals += ", "; types += ", "; }
                vals += f.value;
                types += f.type;
                same &= f.type == fields[i].type;
                abi += "\t" + f.kind;
            }
            abi += "\n";
            if (end - i > 1) {
                types = same ? "Vec<" + fields[i].type + ">" : "(" + types + ")";
                vals = same ? "[" + vals + "]" : "(" + vals + ")";
            }
            if ((same || fields.size() > 32) && end - i > 1)
                source += "pub fn " + name + "() -> " + types + " { " + vals + " }\n";
            else
                source += "pub const " + name + ": " + types + " = " + vals + "\n";
            i = end;
        }
    }

    void variable(GlobalValue &g, StringRef line, string &abi) {
        const Constant *init;
        if (auto *var = dyn_cast<GlobalVariable>(&g)) init = var->getInitializer();
        else if (auto *alias = dyn_cast<GlobalAlias>(&g)) init = alias->getAliasee();
        else init = cast<GlobalIFunc>(g).getResolver();
        auto operand = readValue(init, slots);
        size_t offset = line.rfind(operand);
        if (auto *var = dyn_cast<GlobalVariable>(&g)) {
            auto marker = (var->isConstant() ? " constant " : " global ") + spelling(g.getValueType()) + " ";
            offset = line.find(marker);
            if (offset != StringRef::npos) offset += marker.size();
        }
        if (offset == StringRef::npos || !line.drop_front(offset).starts_with(operand))
            reject("unrecognized initializer " + line.take_front(150));
        fields.clear();
        auto layout = value(init);
        if (fields.empty()) reject("missing static input " + line.take_front(150));
        ++globals;
        values += fields.size();
        abi += "@G\t" + line.take_front(offset).str() + layout + line.drop_front(offset + operand.size()).str() + "\n";
        declarations(g.getName().str(), abi);
    }

public:
    Initializers(Module &m, ModuleSlotTracker &tracker) : slots(tracker) {
        for (auto &g : m.globals()) {
            if (g.hasInitializer() && !g.getName().starts_with("llvm."))
                definitions.emplace(readValue(&g, slots), &g);
        }
        for (auto &a : m.aliases()) definitions.emplace(readValue(&a, slots), &a);
        for (auto &i : m.ifuncs()) definitions.emplace(readValue(&i, slots), &i);
    }
    void write(StringRef text, string &abi) {
        while (!text.empty()) {
            auto [line, rest] = text.split('\n');
            text = rest;
            if (line.starts_with("module asm(") && line.ends_with(")")) {
                abi += "@T\t" + line.drop_front(11).drop_back().str() + "\n";
                if (!text.starts_with("    \"")) reject("empty module assembly group");
                while (text.starts_with("    \"")) {
                    auto [quoted, next] = text.split('\n');
                    if (!quoted.ends_with("\"")) reject("unterminated module assembly");
                    auto name = "module_asm_" + to_string(assembly++);
                    source += "pub const " + name + ": str = " + assemblyLiteral(quoted.drop_front(5).drop_back()) + "\n";
                    abi += "@L\t" + name + "\n";
                    text = next;
                }
                continue;
            }
            if (line.starts_with("module asm \"") && line.ends_with("\"")) {
                auto name = "module_asm_" + to_string(assembly++);
                source += "pub const " + name + ": str = " + assemblyLiteral(line.drop_front(12).drop_back()) + "\n";
                abi += "@M\t" + name + "\n";
                continue;
            }
            if (line.starts_with("module asm")) reject("unsupported module assembly form");
            if (line.starts_with("@")) {
                auto it = definitions.find(line.split(" = ").first.str());
                if (it != definitions.end()) {
                    variable(*it->second, line, abi);
                    definitions.erase(it);
                    continue;
                }
            }
            abi += line.str() + "\n";
        }
        if (!definitions.empty()) reject("missing global " + definitions.begin()->first);
    }
    string data() const {
        string fill = hasFill ? "@derive(Copy)\npub enum Fill { zero, undefined, poison }\n\n" : "";
        return source.empty() ? "" : fill + source + "\n";
    }
    unsigned count() const { return globals; }
    unsigned countValues() const { return values; }
};
}

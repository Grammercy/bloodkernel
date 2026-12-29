// SPDX-License-Identifier: GPL-2.0-only
#include "lift/services.h"
#include <llvm/IR/IRBuilder.h>
#include <llvm/IR/InstIterator.h>
#include <llvm/IR/IntrinsicInst.h>
#include <llvm/IR/Verifier.h>
#include <llvm/IRReader/IRReader.h>
#include <llvm/Support/MemoryBuffer.h>
#include <llvm/Support/SourceMgr.h>

using namespace bk;

[[noreturn]] static void invalid(const Twine &where) {
    errs() << "stock binding: " << where << "\n";
    std::exit(1);
}

static Value *convert(IRBuilder<> &b, Value *v, Type *target) {
    if (target == v->getType()) return v;
    if (target->isIntegerTy(64) && v->getType()->isPointerTy())
        return b.CreatePtrToInt(v, target);
    if (target->isPointerTy() && v->getType()->isIntegerTy(64))
        return b.CreateIntToPtr(v, target);
    if (target->isIntegerTy(1) && v->getType()->isIntegerTy(8))
        return b.CreateTrunc(v, target);
    if (target->isIntegerTy(8) && v->getType()->isIntegerTy(1))
        return b.CreateZExt(v, target);
    invalid("operand type " + spelling(v->getType()) + " cannot bind " + spelling(target));
}

using Rules = std::map<string, string>;
static Rules rules(StringRef abi) {
    Rules out;
    while (!abi.empty()) {
        auto [line, rest] = abi.split('\n');
        abi = rest;
        if (line == "@IR") break;
        if (line.starts_with("@S\t") || line == "BLOOD-KERNEL-5") continue;
        StringRef key = line;
        if (key.consume_front("@C\t")) key = key.split('\t').second;
        else key.consume_front("@A\t");
        key = key.split('\t').first;
        if (!out.emplace(key.str(), line.str()).second) invalid("duplicate binding " + key);
    }
    return out;
}

static string key(StringRef invocation) {
    if (!invocation.consume_front("Kernel.")) return {};
    return invocation.split('(').first.str();
}

struct Operation {
    std::unique_ptr<Instruction, ValueDeleter> model;
    std::vector<unsigned> operands;

    explicit Operation(Instruction &i) : model(i.clone()) {
        model->setDebugLoc({});
        model->dropUnknownNonDebugMetadata();
        auto *call = dyn_cast<CallBase>(model.get());
        if (call && !call->getCalledFunction() && !call->isInlineAsm())
            invalid("indirect calls require a separate argument order");
        for (auto &use : model->operands()) {
            if (call && call->isCallee(&use)) continue;
            if (isa<BasicBlock>(use.get()) && isa<CallBrInst>(i)) {
                use.set(nullptr);
                continue;
            }
            if (isa<MetadataAsValue, BasicBlock>(use.get())) invalid("non-value kernel operand");
            operands.push_back(use.getOperandNo());
            use.set(PoisonValue::get(use.get()->getType()));
        }
    }
    Value *apply(IRBuilder<> &builder, CallInst &service) const {
        if (operands.size() != service.arg_size()) invalid("operand count");
        if (isa<CallBrInst>(model.get())) invalid("missing asm goto dispatch");
        auto *i = model->clone();
        for (unsigned n = 0; n < operands.size(); ++n) {
            unsigned index = operands[n];
            Value *v = service.getArgOperand(n);
            i->setOperand(index, convert(builder, v, i->getOperand(index)->getType()));
        }
        return builder.Insert(i);
    }
    void branch(CallInst &service) const {
        auto *asmBranch = dyn_cast<CallBrInst>(model.get());
        auto *jump = dyn_cast_or_null<CallInst>(service.getNextNode());
        auto *cmp = jump ? dyn_cast_or_null<ICmpInst>(jump->getNextNode()) : nullptr;
        auto *br = cmp ? dyn_cast_or_null<BranchInst>(cmp->getNextNode()) : nullptr;
        if (!asmBranch || !asmBranch->isInlineAsm() || !asmBranch->getType()->isVoidTy() ||
            asmBranch->getNumIndirectDests() != 1 || asmBranch->hasOperandBundles() ||
            operands.size() != service.arg_size() || !br || !br->isConditional() ||
            !jump->getCalledFunction() || jump->getCalledFunction()->getName() != "bk_jump_index" ||
            !jump->hasOneUse() || !cmp->hasOneUse() || !cmp->isEquality() ||
            br->getCondition() != cmp || cmp->getOperand(0) != jump ||
            !isa<ConstantInt>(cmp->getOperand(1)) || !cast<ConstantInt>(cmp->getOperand(1))->isZero())
            invalid("unrecognized asm goto dispatch");
        IRBuilder<> builder(&service);
        std::vector<Value *> args;
        for (unsigned n = 0; n < operands.size(); ++n)
            args.push_back(convert(builder, service.getArgOperand(n), asmBranch->getArgOperand(n)->getType()));
        unsigned zero = cmp->getPredicate() == ICmpInst::ICMP_EQ ? 0 : 1;
        auto *bound = CallBrInst::Create(asmBranch->getFunctionType(), asmBranch->getCalledOperand(),
                                         br->getSuccessor(zero), {br->getSuccessor(1 - zero)},
                                         args, "", service.getIterator());
        bound->setAttributes(asmBranch->getAttributes());
        br->eraseFromParent();
        cmp->eraseFromParent();
        jump->eraseFromParent();
        service.eraseFromParent();
    }
};

struct Kernel {
    std::map<string, Function *> bodies;
    std::map<string, Constant *> constants;
    std::map<string, Operation> bindings;
    Kernel(Module &m, const Rules &source) {
        ModuleSlotTracker slots(&m);
        Services services(slots);
        std::set<string> symbols;
        for (auto &f : m) {
            if (f.isDeclaration()) continue;
            bodies.emplace(uniqueName(symbols, "k_" + identifier(f.getName())), &f);
            services.enter(f);
            for (auto &i : instructions(f)) {
                for (auto &u : i.operands()) {
                    auto *c = dyn_cast<Constant>(u.get());
                    if (!c || (isa<CallBase>(i) && cast<CallBase>(i).isCallee(&u))) continue;
                    auto name = key(services.value(c));
                    if (!name.empty()) constants.try_emplace(name, c);
                }
                if (isa<PHINode, BranchInst, SwitchInst, ReturnInst, UnreachableInst>(i)) continue;
                if ((i.isTerminator() && !isa<CallBrInst>(i)) || isa<AllocaInst>(i))
                    invalid("unsupported operation in " + f.getName());
                auto name = key(services.emit(i));
                if (source.contains(name)) bindings.try_emplace(name, i);
            }
        }
        Rules actual = rules(services.abi());
        for (auto &[name, rule] : source) {
            if (!actual.contains(name) || rule != actual.at(name))
                invalid("inconsistent machine binding " + name);
        }
    }
    Value *lower(CallInst &call) const {
        Function *fn = call.getCalledFunction();
        if (!fn) invalid("indirect dependency");
        StringRef symbol = fn->getName();
        if (!symbol.consume_front("bk_")) invalid("runtime dependency " + symbol);
        string name = symbol.str();
        IRBuilder<> b(&call);
        Value *replacement;
        if (auto pos = constants.find(name); pos != constants.end()) {
            if (call.arg_size()) invalid("constant takes no parameters");
            replacement = pos->second;
        } else if (auto pos = bindings.find(name); pos != bindings.end()) {
            replacement = pos->second.apply(b, call);
        } else invalid("unresolved service " + symbol);
        return convert(b, replacement, call.getType());
    }
    void bind(Function &target, Function &body) const {
        if (target.arg_size() != body.arg_size() || target.isVarArg()) invalid("signature mismatch");
        for (auto &block : body) for (auto &i : make_early_inc_range(block)) {
            if (isa<AllocaInst>(i) || i.getType()->isVectorTy()) invalid("unexpected stack or vector use");
            auto *call = dyn_cast<CallInst>(&i);
            if (!call) continue;
            auto *fn = call->getCalledFunction();
            if (fn && fn->getName().starts_with("bk_asm_goto_")) {
                auto op = bindings.find(fn->getName().drop_front(3).str());
                if (op == bindings.end()) invalid("unknown jump binding");
                op->second.branch(*call);
                break;
            }
            if (fn && fn->getName() == "__blood_trap_division_by_zero") {
                if (!isa_and_nonnull<UnreachableInst>(call->getNextNode()))
                    invalid("division guard has a reachable successor");
                auto *trap = llvm::Intrinsic::getOrInsertDeclaration(target.getParent(), llvm::Intrinsic::trap);
                IRBuilder<>(call).CreateCall(trap);
            } else if (fn && fn->getName() == "__blood_trap_assertion_failed") {
                auto *prev = dyn_cast_or_null<CallInst>(call->getPrevNode());
                if (!prev || !prev->isInlineAsm() ||
                        !cast<InlineAsm>(prev->getCalledOperand())->getAsmString().contains("ud2") ||
                        !isa_and_nonnull<UnreachableInst>(call->getNextNode()))
                    invalid("residual dispatch assertion in " + body.getName());
            } else {
                auto *value = lower(*call);
                if (!call->getType()->isVoidTy()) call->replaceAllUsesWith(value);
            }
            call->eraseFromParent();
        }
        for (auto &block : target) block.dropAllReferences();
        while (!target.empty()) target.front().eraseFromParent();
        target.splice(target.end(), &body);
        IRBuilder<> b(&*target.getEntryBlock().getFirstInsertionPt());
        for (auto &arg : body.args())
            arg.replaceAllUsesWith(convert(b, target.getArg(arg.getArgNo()), arg.getType()));
        for (auto &block : target) {
            auto *exit = dyn_cast<ReturnInst>(block.getTerminator());
            if (!exit) continue;
            if (target.getReturnType()->isVoidTy()) {
                auto *value = dyn_cast_or_null<ConstantInt>(exit->getReturnValue());
                if (value && value->getType()->isIntegerTy(8) && value->isZero()) {
                    ReturnInst::Create(target.getContext(), nullptr, exit->getIterator());
                    exit->eraseFromParent();
                } else if (exit->getReturnValue()) invalid("invalid unit return");
                continue;
            }
            if (!exit->getReturnValue()) invalid("missing return value");
            b.SetInsertPoint(exit);
            exit->setOperand(0, convert(b, exit->getReturnValue(), target.getReturnType()));
        }
    }
};

int main(int argc, char **argv) {
    if (argc != 4) invalid("expected kernel IR, stock IR and unit ABI");
    LLVMContext ctx;
    auto read = [&](const char *path) {
        SMDiagnostic error;
        auto m = parseIRFile(path, error, ctx);
        if (!m) { error.print(path, errs()); invalid("parse failure"); }
        if (verifyModule(*m, &errs())) invalid("invalid module");
        return m;
    };
    auto m = read(argv[1]), stock = read(argv[2]);
    auto abi = MemoryBuffer::getFile(argv[3]);
    if (!abi) invalid("missing ABI");
    if (!m->getTargetTriple().isX86() || m->getDataLayout().getPointerSize() != 8)
        invalid("expected an x86-64 kernel object");
    {
        Kernel kernel(*m, rules((*abi)->getBuffer()));
        if (kernel.bodies.empty()) invalid("no functions in this unit");
        for (auto &body : *stock) {
            if (body.isDeclaration()) continue;
            StringRef name = body.getName();
            if (!name.starts_with("blood$linux_unit_") || !name.contains(".k_"))
                invalid("unrecognized stock definition: " + name);
            auto symbol = name.split('.').second.split('$').first.str();
            auto entry = kernel.bodies.find(symbol);
            if (entry == kernel.bodies.end()) invalid("unexpected definition: " + symbol);
            kernel.bind(*entry->second, body);
            kernel.bodies.erase(entry);
        }
        if (!kernel.bodies.empty()) invalid("uncompiled function: " + kernel.bodies.begin()->first);
    }
    if (verifyModule(*m, &errs())) invalid("invalid result");
    m->print(outs(), nullptr);
}

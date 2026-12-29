kallsyms()
{
	is_enabled CONFIG_KALLSYMS_ALL && is_enabled CONFIG_64BIT || exit 1
	info BLOOD "${2}.o"
	${CC} ${NOSTDINC_FLAGS} ${LINUXINCLUDE} ${KBUILD_CPPFLAGS} \
	      ${KBUILD_AFLAGS} ${KBUILD_AFLAGS_KERNEL} -c -o "${2}.o" "${BK_PORT}/src/${2}.blood"

	kallsymso_prev="${kallsymso:-}"
	kallsymso=${2}.o
}

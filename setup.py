import sys

from setuptools import Extension, setup

if sys.platform == "linux":
    import shlex
    import subprocess

    cflags = shlex.split(
    subprocess.check_output(
            ["pkg-config", "--cflags", "libpipewire-0.3"],
            text=True,
        )
    )
    libs = shlex.split(
        subprocess.check_output(
            ["pkg-config", "--libs", "libpipewire-0.3"],
            text=True,
        )
    )

    include_dirs = [flag[2:] for flag in cflags if flag.startswith("-I")]
    compile_args = [flag for flag in cflags if not flag.startswith("-I")]

    print(f"{include_dirs = }, {compile_args = }, {libs = }")

    setup(
        ext_modules=[
            Extension(
                name="pipewire_util",
                sources = ["lib/pipewire_util.c"],
                include_dirs = include_dirs,
                extra_compile_args=compile_args,
                extra_link_args=libs,
            ),
        ]
    )
else:
    setup()

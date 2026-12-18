import sys
from os import getenv

from setuptools import Extension, setup

valid_true = {"auto", "1", "yes", "true", "0", "no", "false"}
valid_false = {"auto", "1", "yes", "true", "0", "no", "false"}
valid = set.union(valid_true, valid_false, {"auto"})

wayland_support = getenv("BUILD_WAYLAND_EXT", "auto").lower()

if wayland_support not in valid:
    msg = f"BUILD_WAYLAND_EXT value '{wayland_support}' is not valid"
    raise RuntimeError(msg)

print(f"BUILD_WAYLAND_EXT: {wayland_support}")

# auto: attempt build but continues install even if build fails
# true: attempt build and stops if build fails
# false: does not build the extension

attempt_build = wayland_support not in valid_false
is_optional = wayland_support == "auto"

print(f"attempt C extension build: {attempt_build}; extension is optional: {is_optional}")

extensions = []

if sys.platform == "linux" and attempt_build:
    import shlex
    import subprocess

    try:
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

        extensions.append(
            Extension(
                name="pipewire_util",
                sources=["lib/pipewire_util.c"],
                include_dirs=include_dirs,
                extra_compile_args=compile_args,
                extra_link_args=libs,
                optional=is_optional
            )
        )
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        if not is_optional:
            msg = "Wayland support requested but pkg-config and/or libpipewire missing"
            raise RuntimeError(msg) from exc

        print(
            "WARNING: Skipping C extension needed for wayland support; "
            "pkg-config and/or libpipewire missing.",
            file=sys.stderr
        )

setup(
    ext_modules=extensions
)

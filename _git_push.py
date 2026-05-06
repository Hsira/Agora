import subprocess, sys, os

os.chdir(r"d:\专家团中间件\agora")

def git(*args):
    result = subprocess.run(["git"] + list(args), capture_output=True, text=True, cwd=r"d:\专家团中间件\agora")
    out = result.stdout.strip()
    err = result.stderr.strip()
    if out:
        print(out)
    if err and result.returncode != 0:
        print(f"STDERR: {err}")
    return result.returncode

print("=== git status ===")
git("status")

print("\n=== git add ===")
git("add", "-A")

print("\n=== git status after add ===")
git("status")

print("\n=== git commit ===")
git("commit", "-m", "feat: initial release of Agora - multi-agent discussion middleware")

print("\n=== git remote ===")
git("remote", "add", "origin", "git@github.com:moyu929/Agora.git")

print("\n=== git branch ===")
git("branch", "-M", "main")

print("\n=== git push ===")
rc = git("push", "-u", "origin", "main")
if rc == 0:
    print("\n✅ PUSH SUCCESS!")
else:
    print(f"\n❌ PUSH FAILED with exit code {rc}")

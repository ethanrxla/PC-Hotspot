# Blood 0.0.26 on Windows x64

With a package named repro, run `blood build repro.main`. The following fails with worker_violation because Env.var reaches a non-shareable extern service. Read SystemRoot before forking and pass the borrowed value into the worker instead.

~~~blood
namespace repro
pub fn main() {
    provide { std.sys.Host, std.tasks.PoolTasks } {
        scope {
            let task = fork { std.sys.Env.var("SystemRoot").is_some() }
            let _ = std.tasks.Task.join_ok(move task)
        }
    }
}
~~~

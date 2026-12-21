# One loop, five languages

Predict the three values of `x` immediately after the addition. Pick a language in
**Editor**, replace the current example with the matching program and press **Run**.
Use **Visualizer** to inspect the loop body. Each language can record a different
number of steps, so compare values on the addition line instead of step numbers.

### Python

```python
x = 10
for i in range(3):
    x += i
print(x)
```

### JavaScript

```js
let x = 10;
for (let i = 0; i < 3; i++) {
  x += i;
}
console.log(x);
```

### C

```c
#include <stdio.h>
int main(void) {
    int x = 10;
    for (int i = 0; i < 3; i++) {
        x += i;
    }
    printf("%d\n", x);
    return 0;
}
```

### C++

```cpp
#include <iostream>
int main() {
    int x = 10;
    for (int i = 0; i < 3; i++) {
        x += i;
    }
    std::cout << x << '\n';
}
```

### Java

Use the filename `Main.java`.

```java
public class Main {
    public static void main(String[] args) {
        int x = 10;
        for (int i = 0; i < 3; i++) {
            x += i;
        }
        System.out.println(x);
    }
}
```

<details>
<summary>Check your prediction</summary>

| i | x before | x after |
| --- | --- | --- |
| 0 | 10 | 10 |
| 1 | 10 | 11 |
| 2 | 11 | 13 |

The first addition executes even though the value stays the same. A list of changed
values alone can hide this iteration. Look at the executed line as well.

</details>

**Extension** — Change the upper bound from 3 to 4. Predict the final value before
running again. Check that the fourth pass adds 3 and the printed output becomes 16.

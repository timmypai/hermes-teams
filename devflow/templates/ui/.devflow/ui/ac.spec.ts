// EPIC 驗收（## 驗收）的每個情境 Sm 寫成一次 scenario()，id = <EPIC>/AC-n.Sm（EPIC = kanban task id）。
// given / when / then 的 title 要與 EPIC 的 Given / When / Then 文字完全相同；Given 一定以 check 斷言前置狀態結束，
// 這樣在改動前的 base 上，情境會在 When / Then 失敗（RED），而不是因為環境沒準備好而失敗。
// ui：像使用者一樣操作（role / label / text 定位），斷言畫面上看得到的結果；Then 之後自動截圖當證據。
// api：只用 request（不開瀏覽器），斷言狀態碼與回應內容。
// 從 './ac' 匯入 scenario，在此實作產品的 Given / When / Then。沒有情境時驗收不通過。

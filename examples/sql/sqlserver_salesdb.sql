-- Demo SOURCE: SQL Server "SalesDB" (needs SQL Server 2022+ for GENERATE_SERIES).
-- Batches are separated by GO lines (scripts/seed_demo.py splits on them).
IF DB_ID('SalesDB') IS NOT NULL BEGIN ALTER DATABASE SalesDB SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE SalesDB; END
GO
CREATE DATABASE SalesDB COLLATE SQL_Latin1_General_CP1_CI_AS
GO
USE SalesDB
GO
CREATE TABLE dbo.Customers (
    CustomerID int IDENTITY(1,1) CONSTRAINT PK_Customers PRIMARY KEY,
    FirstName  nvarchar(100) NOT NULL,
    LastName   nvarchar(100) NOT NULL,
    Email      nvarchar(320) NOT NULL CONSTRAINT UX_Customers_Email UNIQUE,
    IsActive   bit NOT NULL CONSTRAINT DF_Customers_IsActive DEFAULT ((1)),
    CreatedAt  datetime2(7) NOT NULL CONSTRAINT DF_Customers_CreatedAt DEFAULT (sysdatetime()),
    RowGuid    uniqueidentifier NOT NULL CONSTRAINT DF_Customers_RowGuid DEFAULT (newid())
);
CREATE INDEX IX_Customers_LastName ON dbo.Customers (LastName, FirstName);
CREATE TABLE dbo.Shippers (
    ShipperID   int IDENTITY(1,1) CONSTRAINT PK_Shippers PRIMARY KEY,
    CompanyName nvarchar(80) NOT NULL
);
CREATE TABLE dbo.Orders (
    OrderID    bigint IDENTITY(1,1) CONSTRAINT PK_Orders PRIMARY KEY,
    CustomerID int NOT NULL CONSTRAINT FK_Orders_Customers REFERENCES dbo.Customers (CustomerID),
    OrderDate  datetime NOT NULL CONSTRAINT DF_Orders_OrderDate DEFAULT (getdate()),
    Status     nvarchar(20) NOT NULL CONSTRAINT DF_Orders_Status DEFAULT (N'NEW'),
    OrderTotal money NOT NULL CONSTRAINT CK_Orders_Total CHECK (OrderTotal >= 0),
    ShipperID  int NULL CONSTRAINT FK_Orders_Shippers REFERENCES dbo.Shippers (ShipperID) ON DELETE SET NULL
);
CREATE INDEX IX_Orders_Status ON dbo.Orders (Status);
CREATE TABLE dbo.AuditLog (
    AuditID   bigint IDENTITY(1,1) CONSTRAINT PK_AuditLog PRIMARY KEY,
    TableName sysname NOT NULL,
    ChangedAt datetime2(3) NOT NULL DEFAULT (sysutcdatetime())
);
GO
CREATE VIEW dbo.vw_CustomerOrders AS
SELECT c.CustomerID, c.Email, COUNT(o.OrderID) AS Orders, SUM(o.OrderTotal) AS Total
FROM dbo.Customers c LEFT JOIN dbo.Orders o ON o.CustomerID = c.CustomerID
GROUP BY c.CustomerID, c.Email
GO
CREATE PROCEDURE dbo.usp_ArchiveOrders @Before datetime AS
BEGIN SET NOCOUNT ON; DELETE FROM dbo.Orders WHERE OrderDate < @Before; END
GO
CREATE TRIGGER dbo.trg_Orders_Audit ON dbo.Orders AFTER INSERT AS
BEGIN SET NOCOUNT ON; INSERT dbo.AuditLog (TableName) VALUES (N'Orders'); END
GO
INSERT dbo.Shippers (CompanyName) VALUES (N'Speedy Express'), (N'United Package'), (N'Federal Shipping');
INSERT dbo.Customers (FirstName, LastName, Email, CreatedAt, RowGuid)
SELECT CONCAT(N'First', value), CONCAT(N'Last', value), CONCAT(N'user', value, N'@example.com'),
       DATEADD(minute, value, '2026-01-01T00:00:00'),
       CAST(CONCAT('00000000-0000-0000-0000-', RIGHT(CONCAT('000000000000', value), 12)) AS uniqueidentifier)
FROM GENERATE_SERIES(1, 500) ORDER BY value;
DISABLE TRIGGER dbo.trg_Orders_Audit ON dbo.Orders;
INSERT dbo.Orders (CustomerID, OrderDate, Status, OrderTotal, ShipperID)
SELECT 1 + value % 500, DATEADD(hour, value, '2026-01-01T08:30:00'), N'SHIPPED',
       CAST(value AS money) * 1.2345, 1 + value % 3
FROM GENERATE_SERIES(1, 5000) ORDER BY value;
ENABLE TRIGGER dbo.trg_Orders_Audit ON dbo.Orders;
GO
